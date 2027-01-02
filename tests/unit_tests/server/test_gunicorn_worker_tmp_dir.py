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
"""Tests for the Docker Gunicorn entrypoint."""

import os
import shutil
import subprocess
import sys
from pathlib import Path
from unittest import SkipTest


def test_worker_tmp_dir(tmp_path: Path) -> None:
    """Pass the default or configured directory as one Gunicorn argument."""
    if sys.platform == "win32" or not shutil.which("bash"):
        raise SkipTest("The Docker entrypoint requires Bash on a Unix-like platform")

    gunicorn = tmp_path / "gunicorn"
    gunicorn.write_text('#!/usr/bin/env bash\nprintf "%s\\n" "$@"\n', encoding="utf-8")
    gunicorn.chmod(0o755)
    script = Path(__file__).resolve().parents[3] / "docker/entrypoints/run-server.sh"
    # Gunicorn recommends a shared-memory filesystem for heartbeat files.
    shared_memory_dir = "/dev/shm"  # noqa: S108
    for override, expected in [
        (None, shared_memory_dir),
        ("", shared_memory_dir),
        ("/custom worker/tmp", "/custom worker/tmp"),
    ]:
        env = os.environ.copy()
        env["PATH"] = f"{tmp_path}{os.pathsep}{env['PATH']}"
        env["FLASK_APP"] = "superset.app:create_app()"
        env.pop("GUNICORN_WORKER_TMP_DIR", None)
        if override is not None:
            env["GUNICORN_WORKER_TMP_DIR"] = override
        result = subprocess.run(  # noqa: S603
            ["bash", str(script)],  # noqa: S607
            env=env,
            check=True,
            capture_output=True,
            text=True,
        )
        args = result.stdout.splitlines()
        assert args.count("--worker-tmp-dir") == 1
        assert args[args.index("--worker-tmp-dir") + 1] == expected
        assert args[-1] == env["FLASK_APP"]
