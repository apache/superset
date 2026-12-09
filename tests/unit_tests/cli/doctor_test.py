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
from __future__ import annotations

import logging
import re
import sys
from typing import Any

import pytest
from click.testing import CliRunner, Result
from flask import current_app
from pytest_mock import MockerFixture

from superset.cli.doctor import doctor
from superset.doctor import checks
from superset.doctor.checks import FAIL, INFO, OK, Result as CheckResult, WARN
from superset.utils import json


@pytest.fixture(autouse=True)
def isolate_logging_and_streams() -> Any:
    """Keep these CLI tests independent of test order.

    Another test that disables logging or swaps sys.stdout/sys.stderr must not
    change what CliRunner captures here, and these tests must not leak either.
    """
    root = logging.getLogger()
    saved = (sys.stdout, sys.stderr, root.handlers[:], root.level)
    disabled = logging.root.manager.disable
    logging.disable(logging.NOTSET)
    try:
        yield
    finally:
        sys.stdout, sys.stderr = saved[0], saved[1]
        root.handlers[:] = saved[2]
        root.setLevel(saved[3])
        logging.disable(disabled)


def _invoke(
    mocker: MockerFixture, results: list[CheckResult], *args: str
) -> tuple[Result, Any]:
    run = mocker.patch("superset.cli.doctor.run_checks", return_value=results)
    return CliRunner().invoke(doctor, list(args)), run


def _result(status: str) -> CheckResult:
    return CheckResult(
        status, f"{status} message", check="cache-backends", area="Cache"
    )


@pytest.mark.parametrize(
    "statuses, args, exit_code",
    [
        ([OK, INFO], [], 0),
        ([OK, WARN], [], 0),
        ([OK, WARN], ["--strict"], 1),
        ([OK, INFO], ["--strict"], 0),
        ([WARN, FAIL], [], 1),
    ],
)
def test_exit_codes(
    mocker: MockerFixture, statuses: list[str], args: list[str], exit_code: int
) -> None:
    result, _ = _invoke(mocker, [_result(s) for s in statuses], *args)

    assert result.exit_code == exit_code, result.output


def test_text_output_groups_and_aligns(mocker: MockerFixture) -> None:
    results = [
        CheckResult(
            WARN, "Shares keys.", "Set a prefix.", check="shared-keyspace", area="Cache"
        ),
        CheckResult(OK, "Off.", check="async-queries", area="Async"),
    ]
    result, _ = _invoke(mocker, results)

    assert result.output.splitlines() == [
        "Cache",
        "  warn  shared-keyspace  Shares keys.",
        " " * 25 + "fix: Set a prefix.",
        "Async",
        "  ok    async-queries    Off.",
        "",
        "0 failed, 1 warning, 0 info.",
    ]


def test_check_option_reaches_runner(mocker: MockerFixture) -> None:
    result, run = _invoke(
        mocker, [], "--check", "async-queries", "--check", "cache-backends"
    )

    assert result.exit_code == 0, result.output
    run.assert_called_once_with(
        ("async-queries", "cache-backends"),
        write=False,
        verbose=False,
        checks=mocker.ANY,
    )


def test_write_option_reaches_runner(mocker: MockerFixture) -> None:
    result, run = _invoke(mocker, [], "--write")

    assert result.exit_code == 0, result.output
    run.assert_called_once_with((), write=True, verbose=False, checks=mocker.ANY)


def test_verbose_option_prints_details(mocker: MockerFixture) -> None:
    results = [
        CheckResult(
            INFO,
            "Two charts.",
            check="cache-timeouts",
            area="Cache",
            details=("chart 1: Sales", "chart 2: Costs"),
        )
    ]
    result, run = _invoke(mocker, results, "-v")

    assert result.exit_code == 0, result.output
    run.assert_called_once_with((), write=False, verbose=True, checks=mocker.ANY)
    lines = result.output.splitlines()
    assert lines[2:4] == [" " * 24 + "- chart 1: Sales", " " * 24 + "- chart 2: Costs"]


def test_unknown_check_is_a_usage_error(mocker: MockerFixture) -> None:
    result, run = _invoke(mocker, [], "--check", "nope")

    assert result.exit_code == 2
    run.assert_not_called()


def test_extra_check_registered_and_listed_runs_end_to_end(
    mocker: MockerFixture,
) -> None:
    """A module that registers its check and is also listed in the config."""
    mine = checks.Check("mine", "Mine", lambda: [CheckResult(OK, "mine ok")])
    mocker.patch.object(checks, "CHECKS", {"mine": mine})
    mocker.patch.dict(current_app.config, {"DOCTOR_EXTRA_CHECKS": [mine]})

    result = CliRunner().invoke(doctor, ["--check", "mine"])

    assert result.exit_code == 0, result.output
    assert "mine ok" in result.output


@pytest.mark.parametrize(
    "error", [ImportError("No module named 'vpn'"), SyntaxError("bad (vpn.py, line 3)")]
)
def test_extra_check_that_cannot_be_imported_is_a_usage_error(
    mocker: MockerFixture, error: Exception
) -> None:
    mocker.patch.dict(current_app.config, {"DOCTOR_EXTRA_CHECKS": ["vpn.check"]})
    mocker.patch.object(checks, "import_string", side_effect=error)

    result = CliRunner().invoke(doctor, [])

    assert result.exit_code == 2
    assert str(error) in result.output


def test_failing_check_is_redacted_end_to_end(mocker: MockerFixture) -> None:
    """A real runner whose check raises an error that carries a Redis URL."""

    def broken() -> list[CheckResult]:
        raise ConnectionError(
            "Error connecting to redis://admin:p@ss/w0rd@redis:6379/0?password=t0ken"
        )

    mocker.patch.object(
        checks, "CHECKS", {"broken": checks.Check("broken", "Cache", broken)}
    )
    result = CliRunner().invoke(doctor, [])

    assert result.exit_code == 1
    for secret in ("admin", "p@ss", "w0rd", "t0ken"):
        assert secret not in result.output
    assert "redis://***@redis:6379/0?password=***" in result.output


def test_real_run_against_test_app() -> None:
    result = CliRunner().invoke(doctor, [])

    # The test app's NullCache data cache warns but does not fail.
    assert result.exit_code == 0, result.output
    assert re.search(
        r"warn  cache-backends +DATA_CACHE_CONFIG uses NullCache\.", result.output
    )
    assert {"Cache", "Async"} <= set(result.output.splitlines())


DETAIL_RESULT = CheckResult(
    WARN,
    "Slow charts.",
    details=("chart 12: Sales",),
    check="cache-backends",
    area="Cache",
)


@pytest.mark.parametrize(
    "statuses, exit_code", [([OK, INFO], 0), ([OK, WARN], 0), ([WARN, FAIL], 1)]
)
def test_export_to_stdout_keeps_exit_codes(
    mocker: MockerFixture, statuses: list[str], exit_code: int
) -> None:
    result, _ = _invoke(mocker, [_result(s) for s in statuses], "--export", "-")

    assert result.exit_code == exit_code, result.output
    # stdout carries the report alone; the table moves to stderr.
    assert result.stdout.startswith("# Superset doctor report\n")
    assert "## Review request" in result.stdout
    assert "failed," not in result.stdout
    assert "failed," in result.stderr


def test_export_to_file_has_details_but_table_does_not(
    mocker: MockerFixture, tmp_path: Any
) -> None:
    path = tmp_path / "report.md"
    result, run = _invoke(mocker, [DETAIL_RESULT], "--export", str(path))

    assert result.exit_code == 0, result.output
    assert run.call_args.kwargs["verbose"] is True
    assert "0 failed, 1 warning, 0 info." in result.stdout
    assert "chart 12" not in result.stdout
    report = path.read_text(encoding="utf-8")
    assert "- warn [cache-backends]: Slow charts." in report
    assert "  - chart 12: Sales" in report


def test_export_json(mocker: MockerFixture, tmp_path: Any) -> None:
    path = tmp_path / "report.json"
    result, _ = _invoke(mocker, [DETAIL_RESULT], "--export", str(path))

    assert result.exit_code == 0, result.output
    bundle = json.loads(path.read_text(encoding="utf-8"))
    assert bundle["results"][0]["details"] == ["chart 12: Sales"]


def test_unwritable_export_is_a_usage_error(
    mocker: MockerFixture, tmp_path: Any
) -> None:
    path = tmp_path / "missing" / "report.md"
    result, _ = _invoke(mocker, [_result(OK)], "--export", str(path))

    assert result.exit_code == 2, result.output
