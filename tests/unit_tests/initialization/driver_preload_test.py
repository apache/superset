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
"""``snowflake.connector`` must be imported during app startup.

Its import installs logging filters by iterating ``logging.Logger.manager
.loggerDict``. Engine specs load on first use inside a request, so left to that
path two threads can race to be the first importer and one raises ``RuntimeError:
dictionary changed size during iteration``. The check runs in a fresh
interpreter because ``sys.modules`` in the test process already holds the
driver.
"""

from __future__ import annotations

import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

pytest.importorskip("snowflake.connector")

REPO_ROOT = Path(__file__).resolve().parents[3]

SCRIPT = textwrap.dedent(
    """
    import sys

    from tests.unit_tests.conftest import build_app

    assert "snowflake.connector" not in sys.modules, "driver loaded before startup"
    build_app()
    assert "snowflake.connector" in sys.modules, "driver not loaded by app startup"
    """
)


def test_app_startup_imports_snowflake_connector() -> None:
    result = subprocess.run(  # noqa: S603
        [sys.executable, "-c", SCRIPT],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )

    assert result.returncode == 0, result.stderr


def test_preload_driver_modules_tolerates_import_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A non-ImportError at import time (e.g. a bad SNOWFLAKE_HOME) must not
    stop startup."""
    from superset.initialization import SupersetAppInitializer

    def _raise(*args: object, **kwargs: object) -> None:
        raise RuntimeError("could not determine home directory")

    monkeypatch.delitem(sys.modules, "snowflake.connector", raising=False)
    import builtins

    real_import = builtins.__import__

    def fake_import(name: str, *args: object, **kwargs: object) -> object:
        if name == "snowflake.connector":
            return _raise()
        return real_import(name, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(builtins, "__import__", fake_import)

    SupersetAppInitializer.preload_driver_modules()
