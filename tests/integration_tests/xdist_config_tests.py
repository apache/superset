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
"""Per-worker DB URIs for running the integration tests under pytest-xdist."""

import os
import subprocess  # noqa: S404
import sys
from pathlib import Path

import pytest

from superset.utils import json

# superset_test_config is `# type: ignore` as a whole, so mypy can't see it.
from tests.integration_tests.superset_test_config import (  # type: ignore[attr-defined]
    xdist_worker_uris,
)

SQLITE_METADATA = "sqlite:////tmp/superset.db?check_same_thread=true"
SQLITE_EXAMPLES = "sqlite:////tmp/examples.db?check_same_thread=true"
POSTGRES = "postgresql://superset:superset@localhost:5432/superset"
MYSQL = "mysql://superset:superset@localhost:3306/superset"


def test_sqlite_files_get_a_copy_per_worker() -> None:
    assert xdist_worker_uris(SQLITE_METADATA, SQLITE_EXAMPLES, "gw1") == (
        "sqlite:////tmp/superset_gw1.db?check_same_thread=true",
        "sqlite:////tmp/examples_gw1.db?check_same_thread=true",
    )


def test_relative_sqlite_path_is_refused() -> None:
    # Flask-SQLAlchemy would open it under the instance folder, while the
    # migrations and the examples engine use the CWD.
    with pytest.raises(RuntimeError, match="absolute path"):
        xdist_worker_uris("sqlite:///test.db", SQLITE_EXAMPLES, "gw0")
    with pytest.raises(RuntimeError, match="absolute path"):
        xdist_worker_uris(SQLITE_METADATA, "sqlite:///examples.db", "gw0")


@pytest.mark.parametrize(
    "metadata_uri, examples_uri",
    [
        # Workers would all write the same metadata rows.
        (POSTGRES, POSTGRES),
        (MYSQL, MYSQL),
        # Mixed backends: SQLite metadata, but every worker would share one
        # examples DB, so one worker's teardown drops tables another uses.
        (SQLITE_METADATA, POSTGRES),
        (SQLITE_METADATA, MYSQL),
        # Nothing on disk to copy.
        ("sqlite://", "sqlite://"),
        (SQLITE_METADATA, "sqlite:///:memory:"),
    ],
)
def test_unisolated_backends_are_refused(metadata_uri: str, examples_uri: str) -> None:
    with pytest.raises(RuntimeError, match="file-based SQLite"):
        xdist_worker_uris(metadata_uri, examples_uri, "gw0")


REPO_ROOT = Path(__file__).resolve().parents[2]


def _load_config(tmp_path: Path, **env: str) -> dict[str, str]:
    """
    Import the test config in a fresh interpreter, as an xdist worker would.

    The config does its per-worker setup at import time, so each case needs
    its own process and its own SUPERSET_HOME.
    """
    base_env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("SUPERSET_", "PYTEST_"))
    }
    result = subprocess.run(  # noqa: S603
        [
            sys.executable,
            "-c",
            "import json\n"
            "import tests.integration_tests.superset_test_config as config\n"
            "print(json.dumps({\n"
            "    'metadata': config.SQLALCHEMY_DATABASE_URI,\n"
            "    'examples': config.SQLALCHEMY_EXAMPLES_URI,\n"
            "    'queue': config.CeleryConfig.task_default_queue,\n"
            "    'cache_prefix': config.CACHE_CONFIG['CACHE_KEY_PREFIX'],\n"
            "}))\n",
        ],
        cwd=REPO_ROOT,
        env={
            **base_env,
            "PYTHONPATH": os.pathsep.join(
                filter(None, [str(REPO_ROOT), os.environ.get("PYTHONPATH")])
            ),
            "SUPERSET_HOME": str(tmp_path),
            **env,
        },
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout.strip().splitlines()[-1])


@pytest.mark.parametrize(
    "metadata_uri, examples_uri",
    [
        ("sqlite:///rel.db", "sqlite:///rel.db"),
        (SQLITE_METADATA, POSTGRES),
    ],
)
def test_worker_without_opt_in_skips_uri_checks(
    tmp_path: Path, metadata_uri: str, examples_uri: str
) -> None:
    # `pytest -n 2 tests/unit_tests` loads this config in every worker too;
    # it must not go through the checks meant for the integration run.
    config = _load_config(
        tmp_path,
        PYTEST_XDIST_WORKER="gw0",
        SUPERSET__SQLALCHEMY_DATABASE_URI=metadata_uri,
        SUPERSET__SQLALCHEMY_EXAMPLES_URI=examples_uri,
    )

    assert config == {
        "metadata": metadata_uri,
        "examples": examples_uri,
        "queue": "celery",
        "cache_prefix": "superset_cache",
    }


def test_worker_without_opt_in_leaves_no_db_copy(tmp_path: Path) -> None:
    base_db = tmp_path / "unittests.integration_tests.db"
    base_db.write_bytes(b"")

    config = _load_config(tmp_path, PYTEST_XDIST_WORKER="gw0")

    assert config["metadata"] == f"sqlite:///{base_db}"
    assert sorted(path.name for path in tmp_path.glob("*.db")) == [base_db.name]


def test_worker_with_opt_in_gets_its_own_copy(tmp_path: Path) -> None:
    base_db = tmp_path / "unittests.integration_tests.db"
    base_db.write_bytes(b"base")

    config = _load_config(
        tmp_path, PYTEST_XDIST_WORKER="gw0", SUPERSET_XDIST_INTEGRATION="1"
    )

    worker_db = tmp_path / "unittests.integration_tests_gw0.db"
    assert config == {
        "metadata": f"sqlite:///{worker_db}",
        "examples": f"sqlite:///{worker_db}",
        "queue": "celery_gw0",
        "cache_prefix": "superset_cache_gw0_",
    }
    assert worker_db.read_bytes() == b"base"


def test_opt_in_alone_changes_nothing(tmp_path: Path) -> None:
    # The controller process and a serial run have no PYTEST_XDIST_WORKER.
    config = _load_config(tmp_path, SUPERSET_XDIST_INTEGRATION="1")

    assert config["queue"] == "celery"
    assert list(tmp_path.glob("*_gw*.db")) == []


class _FakeProcess:
    def __init__(self, returncode: int | None) -> None:
        self.returncode = returncode

    def poll(self) -> int | None:
        return self.returncode


def test_celery_wait_returns_once_the_worker_answers() -> None:
    from tests.integration_tests.conftest import wait_for_celery_worker

    answers = iter([False, False, True])

    wait_for_celery_worker(
        _FakeProcess(None), lambda: next(answers), "celery_gw0.log", interval=0
    )

    assert list(answers) == []


def test_celery_wait_fails_fast_when_the_worker_exits() -> None:
    from tests.integration_tests.conftest import wait_for_celery_worker

    with pytest.raises(RuntimeError, match=r"exited with code 2.*celery_gw0\.log"):
        wait_for_celery_worker(
            _FakeProcess(2), lambda: False, "celery_gw0.log", interval=0
        )


def test_celery_wait_times_out_naming_the_log() -> None:
    from tests.integration_tests.conftest import wait_for_celery_worker

    with pytest.raises(RuntimeError, match=r"did not answer.*celery_gw0\.log"):
        wait_for_celery_worker(
            _FakeProcess(None),
            lambda: False,
            "celery_gw0.log",
            timeout=0,
            interval=0,
        )
