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

from superset.doctor.checks import CHECKS, FAIL, INFO, run_checks, WARN

COLORS = {"ok": "green", INFO: "blue", WARN: "yellow", FAIL: "red"}


@click.command()
@with_appcontext
@click.option(
    "--check",
    "check_ids",
    multiple=True,
    type=click.Choice([check.id for check in CHECKS]),
    help="Run only this check. Can be repeated.",
)
@click.option("--strict", is_flag=True, help="Exit with 1 when a check warns.")
def doctor(check_ids: tuple[str, ...], strict: bool) -> None:
    """Check the deployment's cache configuration.

    Only reads config. Exits with 1 when a check fails, or warns with --strict.
    """
    results = run_checks(check_ids)

    width = max((len(r.check) for r in results), default=0)
    area = None
    for result in results:
        if result.area != area:
            area = result.area
            click.echo(area)
        status = click.style(f"{result.status:<6}", fg=COLORS[result.status])
        click.echo(f"  {status}{result.check:<{width}}  {result.message}")
        if result.fix:
            click.echo(f"{' ' * (width + 10)}fix: {result.fix}")
    counts = {s: sum(r.status == s for r in results) for s in (FAIL, WARN, INFO)}
    warnings = f"{counts[WARN]} warning{'' if counts[WARN] == 1 else 's'}"
    click.echo(f"\n{counts[FAIL]} failed, {warnings}, {counts[INFO]} info.")

    if counts[FAIL] or (strict and counts[WARN]):
        raise SystemExit(1)
