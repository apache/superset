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
"""Canvas commands."""

from __future__ import annotations

import logging

import click
from flask.cli import with_appcontext

from superset import security_manager
from superset.utils.core import override_user

logger = logging.getLogger(__name__)


@click.group()
def canvas() -> None:
    """Work with canvases."""


@canvas.command("from-dashboard")
@with_appcontext
@click.argument("dashboard", required=True)
@click.option("--title", "-t", default=None, help="Title of the new canvas.")
@click.option("--slug", "-s", default=None, help="URL slug of the new canvas.")
@click.option(
    "--username",
    "-u",
    default="admin",
    help="Convert as this user; the canvas is theirs and shows what they may see.",
)
def from_dashboard(
    dashboard: str, title: str | None, slug: str | None, username: str
) -> None:
    """Copy a dashboard (by id or slug) into a new canvas and report what was left out."""  # noqa: E501
    # pylint: disable=import-outside-toplevel
    from superset.commands.canvas.convert_dashboard import (
        ConvertDashboardToCanvasCommand,
    )
    from superset.commands.dashboard.exceptions import (
        DashboardAccessDeniedError,
        DashboardNotFoundError,
    )

    user = security_manager.find_user(username=username)
    if user is None:
        raise click.BadParameter(
            f"User '{username}' not found.", param_hint="'--username'"
        )
    with override_user(user=user):
        try:
            converted = ConvertDashboardToCanvasCommand(dashboard, title, slug).run()
        except DashboardNotFoundError as ex:
            raise click.ClickException(f"Dashboard {dashboard!r} not found") from ex
        except DashboardAccessDeniedError as ex:
            raise click.ClickException(
                f"User {username!r} cannot read dashboard {dashboard!r}"
            ) from ex
    click.secho(
        f"Created canvas {converted.canvas.id} ({converted.canvas.url})", fg="green"
    )
    for issue in converted.report:
        where = f" [{issue.source}]" if issue.source else ""
        click.echo(f"  - {issue.code}{where}: {issue.message}")
    if not converted.report:
        click.echo("  Everything on the dashboard was carried over.")
    for issue in converted.notices:
        click.echo(f"  Note: {issue.message}")
