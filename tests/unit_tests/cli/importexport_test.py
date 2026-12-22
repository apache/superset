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
from collections.abc import Callable, Iterator
from pathlib import Path
from unittest.mock import MagicMock
from zipfile import ZipFile

import click
import pytest
from click.testing import CliRunner
from flask import g
from pytest_mock import MockerFixture

from superset.cli.importexport import (
    export_dashboards,
    export_datasources,
    import_dashboards,
)

EXPORT_COMMANDS = [
    pytest.param(
        export_dashboards,
        "superset.commands.dashboard.export.ExportDashboardsCommand",
        id="export_dashboards",
    ),
    pytest.param(
        export_datasources,
        "superset.commands.dataset.export.ExportDatasetsCommand",
        id="export_datasources",
    ),
]


def _mock_export(mocker: MockerFixture, command_path: str) -> MagicMock:
    """Stub out the DB query and the export command so no metadata DB is needed."""
    db = mocker.patch("superset.cli.importexport.db")
    db.session.query.return_value.all.return_value = []
    command = mocker.patch(command_path)
    command.return_value.run.return_value = iter([])
    return mocker.patch("superset.cli.importexport.security_manager.find_user")


@pytest.mark.parametrize("command,command_path", EXPORT_COMMANDS)
def test_export_uses_given_username(
    mocker: MockerFixture,
    app_context: None,
    tmp_path: Path,
    command: click.Command,
    command_path: str,
) -> None:
    """The export runs as the user passed with --username."""
    find_user = _mock_export(mocker, command_path)
    find_user.return_value = MagicMock()

    result = CliRunner().invoke(
        command, ["--username", "alice", "-f", str(tmp_path / "export.zip")]
    )

    assert result.exit_code == 0, result.output
    find_user.assert_called_once_with(username="alice")


@pytest.mark.parametrize("command,command_path", EXPORT_COMMANDS)
def test_export_defaults_to_admin(
    mocker: MockerFixture,
    app_context: None,
    tmp_path: Path,
    command: click.Command,
    command_path: str,
) -> None:
    """Without --username the export keeps running as "admin"."""
    find_user = _mock_export(mocker, command_path)
    find_user.return_value = MagicMock()

    result = CliRunner().invoke(command, ["-f", str(tmp_path / "export.zip")])

    assert result.exit_code == 0, result.output
    find_user.assert_called_once_with(username="admin")


@pytest.mark.parametrize("command,command_path", EXPORT_COMMANDS)
def test_export_unknown_username(
    mocker: MockerFixture,
    app_context: None,
    tmp_path: Path,
    command: click.Command,
    command_path: str,
) -> None:
    """An unknown user fails with a usage error instead of exporting."""
    find_user = _mock_export(mocker, command_path)
    find_user.return_value = None

    result = CliRunner().invoke(
        command, ["-u", "nobody", "-f", str(tmp_path / "export.zip")]
    )

    assert result.exit_code == 2
    assert "User 'nobody' not found." in result.output
    assert not (tmp_path / "export.zip").exists()


@pytest.mark.parametrize("command,command_path", EXPORT_COMMANDS)
def test_export_restores_previous_user(
    mocker: MockerFixture,
    app_context: None,
    tmp_path: Path,
    command: click.Command,
    command_path: str,
) -> None:
    """
    The export runs as the chosen user and puts the previous user back after.

    The real export commands do their work lazily, while the generator is iterated
    and inside each file's content callback, so the user is checked at both points
    rather than only when ``run()`` is called.
    """
    find_user = _mock_export(mocker, command_path)
    export_user = MagicMock(name="alice")
    find_user.return_value = export_user
    previous_user = MagicMock(name="previous")
    g.user = previous_user

    seen_users: dict[str, object] = {}

    def content() -> str:
        seen_users["content"] = g.user
        return "key: value\n"

    def run() -> Iterator[tuple[str, Callable[[], str]]]:
        seen_users["iteration"] = g.user
        yield "metadata.yaml", content

    export_command = mocker.patch(command_path)
    export_command.return_value.run.side_effect = run

    result = CliRunner().invoke(
        command, ["--username", "alice", "-f", str(tmp_path / "export.zip")]
    )

    assert result.exit_code == 0, result.output
    assert seen_users == {"iteration": export_user, "content": export_user}
    assert g.user is previous_user
    with ZipFile(tmp_path / "export.zip") as bundle:
        names = bundle.namelist()
    assert len(names) == 1
    assert names[0].endswith("/metadata.yaml")


@pytest.mark.parametrize(
    "args,overwrite_all",
    [
        pytest.param([], False, id="default"),
        pytest.param(["--overwrite-all"], True, id="overwrite-all"),
    ],
)
def test_import_dashboards_overwrite_all(
    mocker: MockerFixture,
    app_context: None,
    tmp_path: Path,
    args: list[str],
    overwrite_all: bool,
) -> None:
    """
    ``--overwrite-all`` makes the import also overwrite the dashboards' charts,
    datasets and databases; without it only the dashboards are overwritten.
    """
    mocker.patch("superset.cli.importexport.security_manager.find_user")
    command = mocker.patch(
        "superset.commands.dashboard.importers.dispatcher.ImportDashboardsCommand"
    )
    command.return_value.warnings = []
    bundle = tmp_path / "dashboard.yaml"
    bundle.write_text("key: value\n")

    result = CliRunner().invoke(
        import_dashboards, ["-p", str(bundle), "-u", "admin", *args]
    )

    assert result.exit_code == 0, result.output
    command.assert_called_once()
    kwargs = command.call_args.kwargs
    assert kwargs["overwrite"] is True
    assert kwargs["overwrite_all"] is overwrite_all
    command.return_value.run.assert_called_once_with()
