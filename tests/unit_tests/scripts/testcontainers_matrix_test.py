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
import shlex
import subprocess
import warnings
from pathlib import Path

import pytest

from scripts import testcontainers_matrix
from superset.utils import json

MATRIX = [
    {"dialect": "postgres", "timeout": 10},
    {"dialect": "cockroachdb", "timeout": 10},
    {"dialect": "trino", "timeout": 10},
    {"dialect": "mysql", "timeout": 10},
]


def _write(root: Path, path: str, text: str = "") -> None:
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A small tree shaped like superset/db_engine_specs and its suites."""
    specs = "superset/db_engine_specs/"
    _write(tmp_path, "superset/__init__.py")
    _write(tmp_path, f"{specs}__init__.py")
    _write(tmp_path, f"{specs}base.py", "import os\n")
    _write(tmp_path, f"{specs}exceptions.py")
    _write(
        tmp_path,
        f"{specs}postgres.py",
        "from superset.db_engine_specs.base import BaseEngineSpec\n"
        "def lazy():\n"
        "    from superset.db_engine_specs.aws_iam import AWSIAMAuthMixin\n",
    )
    _write(tmp_path, f"{specs}aws_iam.py")
    _write(
        tmp_path,
        f"{specs}cockroachdb.py",
        "from .postgres import PostgresEngineSpec\n",
    )
    _write(
        tmp_path,
        f"{specs}presto.py",
        "from superset.db_engine_specs import base\n",
    )
    _write(
        tmp_path,
        f"{specs}trino.py",
        "from superset.db_engine_specs.presto import PrestoBaseEngineSpec\n",
    )
    _write(tmp_path, f"{specs}mysql.py", "from . import base\n")
    _write(tmp_path, f"{specs}databricks.py", "from .base import BaseEngineSpec\n")
    tests = "tests/testcontainers/db_engine_specs/"
    for dialect, module in [
        ("postgres", "postgres"),
        ("cockroachdb", "cockroachdb"),
        ("trino", "trino"),
        ("mysql", "mysql"),
    ]:
        _write(
            tmp_path,
            f"{tests}test_{dialect}.py",
            f"from superset.db_engine_specs.{module} import Spec\n",
        )
    _write(tmp_path, f"{tests}_driver.py")
    return tmp_path


def _dialects(repo: Path, *changed: str) -> list[str]:
    selected, _ = testcontainers_matrix.select(MATRIX, list(changed), repo)
    return [str(entry["dialect"]) for entry in selected]


def test_engine_without_a_suite_runs_nothing(repo: Path) -> None:
    assert _dialects(repo, "superset/db_engine_specs/databricks.py") == []


def test_non_python_file_runs_nothing(repo: Path) -> None:
    assert _dialects(repo, "superset/db_engine_specs/README.md") == []


def test_spec_runs_itself_and_subclasses(repo: Path) -> None:
    assert _dialects(repo, "superset/db_engine_specs/postgres.py") == [
        "postgres",
        "cockroachdb",
    ]


def test_relative_import_is_followed(repo: Path) -> None:
    assert _dialects(repo, "superset/db_engine_specs/cockroachdb.py") == ["cockroachdb"]


def test_parent_spec_reaches_through_imports(repo: Path) -> None:
    assert _dialects(repo, "superset/db_engine_specs/presto.py") == ["trino"]


def test_lazy_import_counts(repo: Path) -> None:
    assert _dialects(repo, "superset/db_engine_specs/aws_iam.py") == [
        "postgres",
        "cockroachdb",
    ]


@pytest.mark.parametrize(
    "changed",
    ["superset/db_engine_specs/base.py", "superset/db_engine_specs/__init__.py"],
)
def test_shared_spec_runs_every_dialect(repo: Path, changed: str) -> None:
    assert _dialects(repo, changed) == [
        "postgres",
        "cockroachdb",
        "trino",
        "mysql",
    ]


def test_own_test_file_runs_that_dialect(repo: Path) -> None:
    assert _dialects(repo, "tests/testcontainers/db_engine_specs/test_mysql.py") == [
        "mysql"
    ]


def test_versioning_suite_is_ignored(repo: Path) -> None:
    assert _dialects(repo, "tests/testcontainers/versioning/test_x.py") == []


@pytest.mark.parametrize(
    "changed",
    [
        "tests/testcontainers/db_engine_specs/_driver.py",
        ".github/workflows/testcontainers.yml",
        "scripts/testcontainers_matrix.py",
        "pyproject.toml",
        "requirements/development.txt",
    ],
)
def test_shared_files_run_the_full_matrix(repo: Path, changed: str) -> None:
    selected, reason = testcontainers_matrix.select(
        MATRIX, ["superset/db_engine_specs/databricks.py", changed], repo
    )
    assert selected == MATRIX
    assert reason.startswith("full matrix")


def test_dialect_without_a_test_file_still_runs(repo: Path) -> None:
    matrix = [*MATRIX, {"dialect": "newdb", "timeout": 10}]
    selected, _ = testcontainers_matrix.select(
        matrix, ["superset/db_engine_specs/databricks.py"], repo
    )
    assert [entry["dialect"] for entry in selected] == ["newdb"]


def _run_main(
    repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    changed: str,
) -> list[dict[str, object]]:
    listing = tmp_path / "changed.txt"
    listing.write_text(changed)
    monkeypatch.setenv("FULL_MATRIX", json.dumps(MATRIX))
    testcontainers_matrix.main(["--changed-files", str(listing), "--root", str(repo)])
    return json.loads(capsys.readouterr().out)


def test_main_prints_the_selection(
    repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    out = _run_main(
        repo, tmp_path, monkeypatch, capsys, "superset/db_engine_specs/presto.py\n"
    )
    assert out == [MATRIX[2]]


def test_main_runs_everything_when_nothing_is_listed(
    repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert _run_main(repo, tmp_path, monkeypatch, capsys, "") == MATRIX


def test_main_runs_everything_on_a_parse_error(
    repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _write(repo, "superset/db_engine_specs/postgres.py", "def broken(:\n")
    out = _run_main(
        repo, tmp_path, monkeypatch, capsys, "superset/db_engine_specs/trino.py\n"
    )
    assert out == MATRIX


def test_test_file_of_a_dialect_not_in_the_matrix_runs_nothing(repo: Path) -> None:
    """A nightly-only dialect is filtered out of the pull request matrix, so
    its own test file is not a shared helper: it runs nothing here, alone or
    next to its engine spec."""
    _write(repo, "superset/db_engine_specs/oceanbase.py", "from . import mysql\n")
    own_test = "tests/testcontainers/db_engine_specs/test_oceanbase.py"
    _write(repo, own_test, "from superset.db_engine_specs.oceanbase import Spec\n")
    assert _dialects(repo, own_test) == []
    assert _dialects(repo, own_test, "superset/db_engine_specs/oceanbase.py") == []


def test_spec_imported_through_a_test_helper_counts(repo: Path) -> None:
    """A suite's relative import of a shared helper is followed, so a spec
    only the helper imports still selects the dialects that use the helper."""
    tests = "tests/testcontainers/db_engine_specs/"
    _write(repo, "tests/__init__.py")
    _write(repo, "tests/testcontainers/__init__.py")
    _write(repo, f"{tests}__init__.py")
    _write(
        repo,
        f"{tests}_driver.py",
        "from superset.db_engine_specs.exceptions import SupersetDBAPIError\n",
    )
    _write(
        repo,
        f"{tests}test_trino.py",
        "from superset.db_engine_specs.trino import Spec\n"
        "from ._driver import require_driver\n",
    )
    assert _dialects(repo, "superset/db_engine_specs/exceptions.py") == ["trino"]


def test_main_prints_an_empty_list_when_nothing_is_selected(
    repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The workflow skips the job by comparing the output with '[]'."""
    listing = tmp_path / "changed.txt"
    listing.write_text("superset/db_engine_specs/databricks.py\n")
    monkeypatch.setenv("FULL_MATRIX", json.dumps(MATRIX))
    assert (
        testcontainers_matrix.main(
            ["--changed-files", str(listing), "--root", str(repo)]
        )
        == 0
    )
    assert capsys.readouterr().out.strip() == "[]"


@pytest.mark.parametrize("full_matrix", [None, "", "[{", '{"dialect": "x"}'])
def test_main_fails_without_a_usable_full_matrix(
    repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    full_matrix: str | None,
) -> None:
    """With no matrix to fall back to, exit non-zero and print nothing, so
    the workflow step falls back to its own copy of the full matrix."""
    listing = tmp_path / "changed.txt"
    listing.write_text("superset/db_engine_specs/presto.py\n")
    if full_matrix is None:
        monkeypatch.delenv("FULL_MATRIX", raising=False)
    else:
        monkeypatch.setenv("FULL_MATRIX", full_matrix)
    assert (
        testcontainers_matrix.main(
            ["--changed-files", str(listing), "--root", str(repo)]
        )
        == 1
    )
    assert capsys.readouterr().out == ""


ALL = ["postgres", "cockroachdb", "trino", "mysql"]


def test_spec_the_app_imports_at_module_level_runs_every_dialect(repo: Path) -> None:
    """Every suite loads the app, so a spec module that code outside the
    engine specs imports when it is loaded reaches all of them, whether or
    not a suite imports that spec itself."""
    _write(
        repo,
        "superset/models/helpers.py",
        "try:\n"
        "    from superset.db_engine_specs.exceptions import SupersetDBAPIError\n"
        "except ImportError:\n"
        "    pass\n",
    )
    _write(
        repo,
        "superset/databases/api.py",
        "class Api:\n    from ..db_engine_specs import databricks\n",
    )
    selected, reason = testcontainers_matrix.select(
        MATRIX, ["superset/db_engine_specs/exceptions.py"], repo
    )
    assert selected == MATRIX
    assert reason.startswith("full matrix")
    assert "superset/models/helpers.py" in reason
    assert _dialects(repo, "superset/db_engine_specs/databricks.py") == ALL
    # Other specs are still narrowed.
    assert _dialects(repo, "superset/db_engine_specs/presto.py") == ["trino"]


def test_app_imports_that_do_not_run_on_load_are_not_followed(repo: Path) -> None:
    """A spec imported inside a function, or only for type checking, is the
    run-time load the selector leaves to the nightly run."""
    _write(
        repo,
        "superset/models/helpers.py",
        "from typing import TYPE_CHECKING\n"
        "if TYPE_CHECKING:\n"
        "    from superset.db_engine_specs.databricks import Spec\n"
        "def lazy():\n"
        "    from superset.db_engine_specs.exceptions import SupersetDBAPIError\n"
        "async def later():\n"
        "    import superset.db_engine_specs.databricks\n",
    )
    assert _dialects(repo, "superset/db_engine_specs/exceptions.py") == []
    assert _dialects(repo, "superset/db_engine_specs/databricks.py") == []


def test_other_type_checking_conditions_are_followed(repo: Path) -> None:
    """Only a plain ``if TYPE_CHECKING:`` is skipped. ``if not TYPE_CHECKING:``
    runs on load, so its imports count."""
    _write(
        repo,
        "superset/models/helpers.py",
        "import typing\n"
        "from typing import TYPE_CHECKING\n"
        "if typing.TYPE_CHECKING:\n"
        "    from superset.db_engine_specs.presto import Spec\n"
        "if not TYPE_CHECKING:\n"
        "    from superset.db_engine_specs.databricks import Spec\n",
    )
    assert _dialects(repo, "superset/db_engine_specs/databricks.py") == ALL
    assert _dialects(repo, "superset/db_engine_specs/presto.py") == ["trino"]


HOSTILE_NAME = "superset/x\n::error::injected ##[error]injected.py"


def _stderr_of_main(
    repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    changed: str,
) -> str:
    listing = tmp_path / "changed.txt"
    listing.write_text(changed)
    monkeypatch.setenv("FULL_MATRIX", json.dumps(MATRIX))
    testcontainers_matrix.main(["--changed-files", str(listing), "--root", str(repo)])
    captured = capsys.readouterr()
    assert json.loads(captured.out) == MATRIX
    return captured.err


def test_file_name_with_a_newline_stays_on_the_reason_line(
    repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The workflow prints the reason to the step log, where a line starting
    with ``::`` is a workflow command. The importing file's name comes from
    disk, not from git, so nothing has quoted it."""
    _write(repo, HOSTILE_NAME, "import superset.db_engine_specs.exceptions\n")
    err = _stderr_of_main(
        repo, tmp_path, monkeypatch, capsys, "superset/db_engine_specs/exceptions.py\n"
    )
    assert err.splitlines() == [
        "full matrix: superset/x\\n::error::injected #\\x23[error]injected.py "
        "imports superset.db_engine_specs.exceptions"
    ]


def test_file_name_with_a_newline_stays_on_the_warning_line(
    repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A syntax error names the file it is in."""
    _write(repo, HOSTILE_NAME, "def broken(:\n")
    err = _stderr_of_main(
        repo, tmp_path, monkeypatch, capsys, "superset/db_engine_specs/exceptions.py\n"
    )
    warning, reason = err.splitlines()
    assert warning.startswith("::warning::Running the full matrix: ")
    assert reason.startswith("full matrix: selector failed (")
    for line in (warning, reason):
        assert "x\\n::error::injected #\\x23[error]injected.py" in line
        assert "##[" not in line


def test_parser_warnings_are_not_printed(repo: Path) -> None:
    """Python prints a parser warning to stderr with the file's name and the
    source line as they are, which would reach the step log unescaped."""
    _write(
        repo,
        HOSTILE_NAME,
        'import superset.db_engine_specs.exceptions\nx = "\\d"  ##[error]injected\n',
    )
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        selected, _ = testcontainers_matrix.select(
            MATRIX, ["superset/db_engine_specs/exceptions.py"], repo
        )
    assert selected == MATRIX
    assert caught == []


def test_exceptions_module_runs_every_dialect_in_this_repository() -> None:
    root = Path(__file__).resolve().parents[3]
    matrix: list[dict[str, object]] = [
        {"dialect": path.stem[len("test_") :]}
        for path in sorted(
            (root / "tests/testcontainers/db_engine_specs").glob("test_*.py")
        )
    ]
    assert len(matrix) > 1
    selected, _ = testcontainers_matrix.select(
        matrix, ["superset/db_engine_specs/exceptions.py"], root
    )
    assert selected == matrix


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(  # noqa: S603
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],  # noqa: S607
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    ).stdout


def test_renamed_test_file_runs_the_dialect_it_was_named_for(repo: Path) -> None:
    """Runs the workflow's own diff command. With rename detection, the diff
    lists only the new name, which is no dialect in the matrix, and the job
    is skipped."""
    workflow = (
        Path(__file__)
        .resolve()
        .parents[3]
        .joinpath(".github/workflows/testcontainers.yml")
    )
    found = re.search(r"git (diff --name-only .*HEAD\^1 HEAD)", workflow.read_text())
    assert found, "the workflow's diff command has changed"
    tests = "tests/testcontainers/db_engine_specs/"
    _git(repo, "init", "-q")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "--no-gpg-sign", "-m", "base")
    _git(repo, "mv", f"{tests}test_trino.py", f"{tests}test_trino_legacy.py")
    _git(repo, "commit", "-q", "--no-gpg-sign", "-m", "rename")
    changed = _git(repo, *shlex.split(found.group(1))).split()
    assert _dialects(repo, *changed) == ["trino"]
