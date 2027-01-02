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


def _gunicorn_args(
    tmp_path: Path, overrides: dict[str, str], script: Path = RUN_SERVER
) -> list[str]:
    """Run the entrypoint against a stub Gunicorn and return its arguments."""
    stub = tmp_path / "gunicorn"
    stub.write_text('#!/usr/bin/env bash\nprintf "%s\\n" "$@"\n')
    stub.chmod(0o755)
    env = {"PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}", "FLASK_APP": "x"}
    env.update(overrides)
    result = subprocess.run(  # noqa: S603
        ["bash", str(script)],  # noqa: S607
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout.splitlines()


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
    overrides = {} if superset_port is None else {"SUPERSET_PORT": superset_port}
    args = _gunicorn_args(tmp_path, overrides)
    assert args[args.index("--bind") + 1] == expected


def test_run_server_worker_tmp_dir(tmp_path: Path) -> None:
    """Use shared memory when available and honor explicit overrides."""
    # Gunicorn recommends shared memory for heartbeat files.
    shared_memory = "/dev/shm"  # noqa: S108
    if not os.path.isdir(shared_memory) or not os.access(shared_memory, os.W_OK):
        return
    args = _gunicorn_args(tmp_path, {})
    assert args.count("--worker-tmp-dir") == 1
    assert args[args.index("--worker-tmp-dir") + 1] == shared_memory
    args = _gunicorn_args(tmp_path, {"GUNICORN_WORKER_TMP_DIR": "/custom worker/tmp"})
    assert args.count("--worker-tmp-dir") == 1
    assert args[args.index("--worker-tmp-dir") + 1] == "/custom worker/tmp"


def test_run_server_without_shared_memory(tmp_path: Path) -> None:
    """Leave temporary directory selection to Gunicorn when shared memory is absent."""
    script = tmp_path / "run-server.sh"
    script.write_text(
        RUN_SERVER.read_text().replace(
            "/dev/shm",  # noqa: S108
            str(tmp_path / "missing-shm"),
        ),
        encoding="utf-8",
    )
    for tmpdir in (str(tmp_path), str(tmp_path / "missing-tmp")):
        args = _gunicorn_args(
            tmp_path, {"TMPDIR": tmpdir, "GUNICORN_WORKER_TMP_DIR": ""}, script
        )
        assert "--worker-tmp-dir" not in args
    args = _gunicorn_args(
        tmp_path, {"GUNICORN_WORKER_TMP_DIR": "/custom worker/tmp"}, script
    )
    assert args.count("--worker-tmp-dir") == 1
    assert args[args.index("--worker-tmp-dir") + 1] == "/custom worker/tmp"
