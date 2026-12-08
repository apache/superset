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
import click
from flask.cli import with_appcontext

from superset.doctor import definitions  # noqa: F401  # registers its checks
from superset.doctor.checks import (
    CHECKS,
    FAIL,
    get_checks,
    INFO,
    redact,
    run_checks,
    WARN,
)

COLORS = {"ok": "green", INFO: "blue", WARN: "yellow", FAIL: "red"}


@click.command()
@with_appcontext
@click.option(
    "--check",
    "check_ids",
    multiple=True,
    help=f"Run only this check: one of {', '.join(CHECKS)}, or a check from "
    "DOCTOR_EXTRA_CHECKS. Can be repeated.",
)
@click.option(
    "--write",
    is_flag=True,
    help="Also run checks that write, such as a test key on each cache.",
)
@click.option(
    "--verbose", "-v", is_flag=True, help="List the objects behind a finding."
)
@click.option("--strict", is_flag=True, help="Exit with 1 when a check warns.")
def doctor(
    check_ids: tuple[str, ...], write: bool, verbose: bool, strict: bool
) -> None:
    """Check the deployment's cache configuration.

    Without --write nothing is written; some checks read the metadata database
    or Redis INFO. Exits with 1 when a check fails, or
    warns with --strict.
    """
    # Validated here, not with click.Choice, so DOCTOR_EXTRA_CHECKS ids work.
    try:
        checks = get_checks()
    except Exception as ex:  # pylint: disable=broad-except
        # A bad DOCTOR_EXTRA_CHECKS entry, such as a module that cannot be
        # imported, is a setup error, not a failed check.
        reason = (str(ex).splitlines() or [type(ex).__name__])[0]
        raise click.UsageError(redact(reason)) from ex
    known = [check.id for check in checks]
    if unknown := [check_id for check_id in check_ids if check_id not in known]:
        raise click.BadParameter(
            f"Unknown check {', '.join(unknown)}. Choose from {', '.join(known)}.",
            param_hint="'--check'",
        )
    results = run_checks(check_ids, write=write, verbose=verbose, checks=checks)

    width = max((len(r.check) for r in results), default=0)
    indent = " " * (width + 10)
    area = None
    for result in results:
        if result.area != area:
            area = result.area
            click.echo(area)
        status = click.style(f"{result.status:<6}", fg=COLORS[result.status])
        click.echo(f"  {status}{result.check:<{width}}  {result.message}")
        if result.fix:
            click.echo(f"{indent}fix: {result.fix}")
        for detail in result.details:
            click.echo(f"{indent}- {detail}")
    counts = {s: sum(r.status == s for r in results) for s in (FAIL, WARN, INFO)}
    warnings = f"{counts[WARN]} warning{'' if counts[WARN] == 1 else 's'}"
    click.echo(f"\n{counts[FAIL]} failed, {warnings}, {counts[INFO]} info.")

    if counts[FAIL] or (strict and counts[WARN]):
        raise SystemExit(1)
