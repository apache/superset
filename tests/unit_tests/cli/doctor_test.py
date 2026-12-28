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

from typing import Any

import pytest
from click.testing import CliRunner, Result
from pytest_mock import MockerFixture

from superset.cli.doctor import doctor
from superset.doctor import checks
from superset.doctor.checks import FAIL, INFO, OK, Result as CheckResult, WARN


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
    run.assert_called_once_with(("async-queries", "cache-backends"))


def test_unknown_check_is_a_usage_error(mocker: MockerFixture) -> None:
    result, run = _invoke(mocker, [], "--check", "nope")

    assert result.exit_code == 2
    run.assert_not_called()


def test_failing_check_is_redacted_end_to_end(mocker: MockerFixture) -> None:
    """A real runner whose check raises an error that carries a Redis URL."""

    def broken() -> list[CheckResult]:
        raise ConnectionError(
            "Error connecting to redis://admin:p@ss/w0rd@redis:6379/0?password=t0ken"
        )

    mocker.patch.object(checks, "CHECKS", [checks.Check("broken", "Cache", broken)])
    result = CliRunner().invoke(doctor, [])

    assert result.exit_code == 1
    for secret in ("admin", "p@ss", "w0rd", "t0ken"):
        assert secret not in result.output
    assert "redis://***@redis:6379/0?password=***" in result.output


def test_real_run_against_test_app() -> None:
    result = CliRunner().invoke(doctor, [])

    # The test app's NullCache data cache warns but does not fail.
    assert result.exit_code == 0, result.output
    assert "warn  cache-backends   DATA_CACHE_CONFIG uses NullCache." in result.output
    assert {"Cache", "Async"} <= set(result.output.splitlines())
