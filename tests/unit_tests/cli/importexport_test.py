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
from click.testing import CliRunner, Result
from flask import g
from pytest_mock import MockerFixture
from sqlalchemy.orm import Session

from superset.cli.importexport import (
    export_dashboards,
    export_datasources,
    import_dashboards,
    legacy_export_dashboards,
)
from superset.models.dashboard import Dashboard
from superset.utils import json

EXPORT_COMMANDS = [
    pytest.param(
        export_dashboards,
        "superset.commands.dashboard.export.ExportDashboardsCommand",
        "superset.daos.dashboard.DashboardDAO.find_all",
        id="export_dashboards",
    ),
    pytest.param(
        export_datasources,
        "superset.commands.dataset.export.ExportDatasetsCommand",
        "superset.daos.dataset.DatasetDAO.find_all",
        id="export_datasources",
    ),
]


def _mock_export(
    mocker: MockerFixture, command_path: str, find_all_path: str
) -> tuple[MagicMock, MagicMock, MagicMock]:
    """Stub out the DB query and the export command so no metadata DB is needed."""
    find_all = mocker.patch(find_all_path, return_value=[])
    command = mocker.patch(command_path)
    command.return_value.run.return_value = iter([])
    find_user = mocker.patch("superset.cli.importexport.security_manager.find_user")
    return find_user, find_all, command


@pytest.mark.parametrize("command,command_path,find_all_path", EXPORT_COMMANDS)
def test_export_uses_given_username(
    mocker: MockerFixture,
    app_context: None,
    tmp_path: Path,
    command: click.Command,
    command_path: str,
    find_all_path: str,
) -> None:
    """The export runs as the user passed with --username."""
    find_user, _, _ = _mock_export(mocker, command_path, find_all_path)
    find_user.return_value = MagicMock()

    result = CliRunner().invoke(
        command, ["--username", "alice", "-f", str(tmp_path / "export.zip")]
    )

    assert result.exit_code == 0, result.output
    find_user.assert_called_once_with(username="alice")


@pytest.mark.parametrize("command,command_path,find_all_path", EXPORT_COMMANDS)
def test_export_defaults_to_admin(
    mocker: MockerFixture,
    app_context: None,
    tmp_path: Path,
    command: click.Command,
    command_path: str,
    find_all_path: str,
) -> None:
    """Without --username the export keeps running as "admin"."""
    find_user, _, _ = _mock_export(mocker, command_path, find_all_path)
    find_user.return_value = MagicMock()

    result = CliRunner().invoke(command, ["-f", str(tmp_path / "export.zip")])

    assert result.exit_code == 0, result.output
    find_user.assert_called_once_with(username="admin")


@pytest.mark.parametrize("command,command_path,find_all_path", EXPORT_COMMANDS)
def test_export_unknown_username(
    mocker: MockerFixture,
    app_context: None,
    tmp_path: Path,
    command: click.Command,
    command_path: str,
    find_all_path: str,
) -> None:
    """An unknown user fails with a usage error instead of exporting."""
    find_user, _, _ = _mock_export(mocker, command_path, find_all_path)
    find_user.return_value = None

    result = CliRunner().invoke(
        command, ["-u", "nobody", "-f", str(tmp_path / "export.zip")]
    )

    assert result.exit_code == 2
    assert "User 'nobody' not found." in result.output
    assert not (tmp_path / "export.zip").exists()


@pytest.mark.parametrize("command,command_path,find_all_path", EXPORT_COMMANDS)
def test_export_restores_previous_user(
    mocker: MockerFixture,
    app_context: None,
    tmp_path: Path,
    command: click.Command,
    command_path: str,
    find_all_path: str,
) -> None:
    """
    The export runs as the chosen user and puts the previous user back after.

    The real export commands do their work lazily, while the generator is iterated
    and inside each file's content callback, so the user is checked at both points
    rather than only when ``run()`` is called.
    """
    find_user, _, export_command = _mock_export(mocker, command_path, find_all_path)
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


@pytest.mark.parametrize("command,command_path,find_all_path", EXPORT_COMMANDS)
def test_export_uses_accessible_ids(
    mocker: MockerFixture,
    app_context: None,
    tmp_path: Path,
    command: click.Command,
    command_path: str,
    find_all_path: str,
) -> None:
    """Collect IDs through the DAO as the export user."""
    find_user, find_all, export_command = _mock_export(
        mocker, command_path, find_all_path
    )
    export_user = find_user.return_value

    def accessible_assets() -> list[MagicMock]:
        """Check the active user when the DAO selects assets."""
        assert g.user is export_user
        return [MagicMock(id=23), MagicMock(id=7)]

    find_all.side_effect = accessible_assets

    result = CliRunner().invoke(
        command, ["--username", "alice", "-f", str(tmp_path / "export.zip")]
    )

    assert result.exit_code == 0, result.exception
    find_all.assert_called_once_with()
    export_command.assert_called_once_with([23, 7])


@pytest.mark.parametrize(
    "command,command_path,find_all_path,expected",
    [
        (*param.values, expected)
        for param, expected in zip(
            EXPORT_COMMANDS,
            ["Exported 2 dashboards as alice", "Exported 2 datasets as alice"],
            strict=True,
        )
    ],
    ids=[param.id for param in EXPORT_COMMANDS],
)
def test_export_reports_count_and_user(
    mocker: MockerFixture,
    app_context: None,
    tmp_path: Path,
    command: click.Command,
    command_path: str,
    find_all_path: str,
    expected: str,
) -> None:
    """Say how many assets were exported and as which user."""
    _, find_all, _ = _mock_export(mocker, command_path, find_all_path)
    find_all.return_value = [MagicMock(id=23, slices=[]), MagicMock(id=7, slices=[])]

    result = CliRunner().invoke(
        command, ["--username", "alice", "-f", str(tmp_path / "export.zip")]
    )

    assert result.exit_code == 0, result.exception
    assert expected in result.output


def _chart(chart_id: int, dataset_id: int) -> MagicMock:
    """A chart with no annotation layers, on the given dataset."""
    return MagicMock(
        id=chart_id, table=MagicMock(id=dataset_id), params="{}", query_context=None
    )


@pytest.mark.parametrize(
    "readable_chart_ids,readable_dataset_ids",
    [
        pytest.param({1}, {10, 20}, id="unreadable-chart"),
        pytest.param({1, 2}, {10}, id="unreadable-dataset"),
    ],
)
def test_export_dashboards_skips_dashboards_it_cannot_fully_export(
    mocker: MockerFixture,
    app_context: None,
    tmp_path: Path,
    readable_chart_ids: set[int],
    readable_dataset_ids: set[int],
) -> None:
    """
    Leave out a dashboard with a chart, or a chart's dataset, the export user
    can't read.

    Exporting it would fail the whole export when the nested export checks the
    IDs, so the dashboard is skipped and named in the log instead.
    """
    _, find_all, export_command = _mock_export(
        mocker,
        "superset.commands.dashboard.export.ExportDashboardsCommand",
        "superset.daos.dashboard.DashboardDAO.find_all",
    )
    charts = {1: _chart(1, dataset_id=10), 2: _chart(2, dataset_id=20)}
    find_all.return_value = [
        MagicMock(id=23, slices=[charts[1]]),
        MagicMock(id=7, dashboard_title="Mixed", slices=[charts[1], charts[2]]),
        MagicMock(id=5, slices=[]),
    ]
    mocker.patch(
        "superset.daos.chart.ChartDAO.find_by_ids",
        side_effect=lambda ids: [
            charts[id_] for id_ in ids if id_ in readable_chart_ids
        ],
    )
    mocker.patch(
        "superset.daos.dataset.DatasetDAO.find_by_ids",
        side_effect=lambda ids, skip_visibility_filter: [
            MagicMock(id=id_) for id_ in ids if id_ in readable_dataset_ids
        ],
    )
    warning = mocker.patch("superset.cli.importexport.logger.warning")

    result = CliRunner().invoke(
        export_dashboards,
        ["--username", "alice", "-f", str(tmp_path / "export.zip")],
    )

    assert result.exit_code == 0, result.exception
    export_command.assert_called_once_with([23, 5])
    assert "Exported 2 dashboards as alice" in result.output
    assert (
        "Skipped 1 dashboard alice can see, but with charts or datasets alice "
        "can't access"
    ) in result.output
    warning.assert_called_once()
    assert "Mixed" in warning.call_args.args


def test_export_dashboards_keeps_dashboard_with_unreadable_annotation_source(
    mocker: MockerFixture, app_context: None, tmp_path: Path
) -> None:
    """
    Export a dashboard whose chart uses an annotation source chart the export user
    can't read.

    The chart export leaves that annotation layer out instead of failing, so the
    dashboard isn't skipped.
    """
    _, find_all, export_command = _mock_export(
        mocker,
        "superset.commands.dashboard.export.ExportDashboardsCommand",
        "superset.daos.dashboard.DashboardDAO.find_all",
    )
    chart = _chart(1, dataset_id=10)
    chart.params = json.dumps(
        {"annotation_layers": [{"sourceType": "line", "value": 2}]}
    )
    find_all.return_value = [MagicMock(id=23, slices=[chart])]
    find_charts = mocker.patch(
        "superset.daos.chart.ChartDAO.find_by_ids",
        side_effect=lambda ids: [chart for id_ in ids if id_ == 1],
    )
    mocker.patch(
        "superset.daos.dataset.DatasetDAO.find_by_ids",
        side_effect=lambda ids, skip_visibility_filter: [
            MagicMock(id=id_) for id_ in ids
        ],
    )

    result = CliRunner().invoke(
        export_dashboards,
        ["--username", "alice", "-f", str(tmp_path / "export.zip")],
    )

    assert result.exit_code == 0, result.exception
    find_charts.assert_any_call([2])
    export_command.assert_called_once_with([23])
    assert "Skipped" not in result.output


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


@pytest.fixture
def import_command(mocker: MockerFixture, tmp_path: Path) -> tuple[MagicMock, Path]:
    mocker.patch("superset.cli.importexport.security_manager.find_user")
    command = mocker.patch(
        "superset.commands.dashboard.importers.dispatcher.ImportDashboardsCommand"
    )
    command.return_value.warnings = []
    bundle = tmp_path / "dashboard.yaml"
    bundle.write_text("key: value\n")
    return command, bundle


@pytest.mark.parametrize("answer", ["n\n", "\n"], ids=["no", "default"])
def test_import_dashboards_overwrite_all_prompt_aborts(
    mocker: MockerFixture,
    app_context: None,
    import_command: tuple[MagicMock, Path],
    answer: str,
) -> None:
    """
    In a terminal, ``--overwrite-all`` asks first, and anything but yes stops
    the import before it touches the target.
    """
    command, bundle = import_command
    mocker.patch("superset.cli.importexport._stdin_is_interactive", return_value=True)

    result = CliRunner().invoke(
        import_dashboards,
        ["-p", str(bundle), "-u", "admin", "--overwrite-all"],
        input=answer,
    )

    assert result.exit_code == 1, result.output
    assert "deletes dataset columns, metrics and annotations" in result.output
    assert "Aborted" in result.output
    command.assert_not_called()


def test_import_dashboards_overwrite_all_prompt_continues_on_yes(
    mocker: MockerFixture,
    app_context: None,
    import_command: tuple[MagicMock, Path],
) -> None:
    """In a terminal, answering yes runs the import with ``overwrite_all``."""
    command, bundle = import_command
    mocker.patch("superset.cli.importexport._stdin_is_interactive", return_value=True)

    result = CliRunner().invoke(
        import_dashboards,
        ["-p", str(bundle), "-u", "admin", "--overwrite-all"],
        input="y\n",
    )

    assert result.exit_code == 0, result.output
    assert "Continue?" in result.output
    assert command.call_args.kwargs["overwrite_all"] is True
    command.return_value.run.assert_called_once_with()


@pytest.mark.parametrize(
    "args,interactive",
    [
        pytest.param(["--overwrite-all", "--yes"], True, id="yes"),
        pytest.param(["--overwrite-all", "-y"], True, id="yes-short"),
        pytest.param([], True, id="no-overwrite-all"),
        pytest.param(["--yes"], True, id="yes-without-overwrite-all"),
    ],
)
def test_import_dashboards_no_prompt(
    mocker: MockerFixture,
    app_context: None,
    import_command: tuple[MagicMock, Path],
    args: list[str],
    interactive: bool,
) -> None:
    """
    ``--yes`` skips the question, and an import without ``--overwrite-all``
    never asks.
    """
    command, bundle = import_command
    mocker.patch(
        "superset.cli.importexport._stdin_is_interactive", return_value=interactive
    )

    result = CliRunner().invoke(
        import_dashboards, ["-p", str(bundle), "-u", "admin", *args]
    )

    assert result.exit_code == 0, result.output
    assert "Continue?" not in result.output
    assert command.call_args.kwargs["overwrite_all"] is ("--overwrite-all" in args)
    command.return_value.run.assert_called_once_with()


def test_import_dashboards_overwrite_all_no_prompt_without_a_terminal(
    app_context: None,
    import_command: tuple[MagicMock, Path],
) -> None:
    """
    Without a terminal on stdin (scripts, CI, ``docker exec`` without ``-t``),
    ``--overwrite-all`` doesn't ask, so existing scripts keep working.
    CliRunner's stdin is not a terminal, so the real check runs here.
    """
    command, bundle = import_command

    result = CliRunner().invoke(
        import_dashboards,
        ["-p", str(bundle), "-u", "admin", "--overwrite-all"],
    )

    assert result.exit_code == 0, result.output
    assert "Continue?" not in result.output
    assert command.call_args.kwargs["overwrite_all"] is True
    command.return_value.run.assert_called_once_with()


def test_import_dashboards_overwrite_all_no_prompt_with_stdin_closed(
    monkeypatch: pytest.MonkeyPatch,
    app_context: None,
    import_command: tuple[MagicMock, Path],
) -> None:
    """
    Python sets ``sys.stdin`` to ``None`` when the process starts with stdin
    closed (``<&-``); the import runs without asking. CliRunner always supplies
    a stdin, so the command is called directly.
    """
    command, bundle = import_command
    monkeypatch.setattr("sys.stdin", None)

    import_dashboards.main(
        ["-p", str(bundle), "-u", "admin", "--overwrite-all"], standalone_mode=False
    )

    assert command.call_args.kwargs["overwrite_all"] is True
    command.return_value.run.assert_called_once_with()


def test_import_dashboards_overwrite_all_prompts_when_stdin_is_a_terminal(
    mocker: MockerFixture,
    monkeypatch: pytest.MonkeyPatch,
    app_context: None,
    import_command: tuple[MagicMock, Path],
) -> None:
    """The real terminal check asks when ``sys.stdin`` reports a terminal."""
    command, bundle = import_command
    stdin = mocker.MagicMock()
    stdin.isatty.return_value = True
    monkeypatch.setattr("sys.stdin", stdin)
    confirm = mocker.patch(
        "superset.cli.importexport.click.confirm", side_effect=click.Abort
    )

    with pytest.raises(click.Abort):
        import_dashboards.main(
            ["-p", str(bundle), "-u", "admin", "--overwrite-all"],
            standalone_mode=False,
        )

    confirm.assert_called_once()
    command.assert_not_called()


def _mock_legacy_export(mocker: MockerFixture, skipped: list[str]) -> MagicMock:
    """Stub the legacy export so it reports ``skipped`` and needs no metadata DB."""

    def export(collected: list[str]) -> str:
        collected.extend(skipped)
        return '{"dashboards": [], "datasources": []}'

    return mocker.patch(
        "superset.utils.dashboard_import_export.export_dashboards",
        side_effect=export,
    )


def test_legacy_export_dashboards_reports_skipped_parts(
    mocker: MockerFixture, app_context: None, tmp_path: Path
) -> None:
    """An export that left parts out says so on stderr, and still writes the file."""
    _mock_legacy_export(mocker, ["Skipping chart 1", "Skipping dataset 999"])
    target = tmp_path / "dashboards.json"

    result = CliRunner().invoke(legacy_export_dashboards, ["-f", str(target)])

    assert result.exit_code == 0, result.exception
    assert "The export is incomplete: 2 parts were left out" in result.stderr
    assert "Skipping chart 1" in result.stderr
    assert "Skipping dataset 999" in result.stderr
    assert result.stdout == ""
    assert json.loads(target.read_text()) == {"dashboards": [], "datasources": []}


def test_legacy_export_dashboards_strict_fails_on_skipped_parts(
    mocker: MockerFixture, app_context: None, tmp_path: Path
) -> None:
    """With ``--strict`` an incomplete export exits non-zero and writes nothing."""
    _mock_legacy_export(mocker, ["Skipping chart 1"])
    target = tmp_path / "dashboards.json"

    result = CliRunner().invoke(
        legacy_export_dashboards, ["-f", str(target), "--strict"]
    )

    assert result.exit_code == 1
    assert "The export is incomplete: 1 part was left out" in result.stderr
    assert result.stdout == ""
    assert not target.exists()


@pytest.mark.parametrize("args", [[], ["--strict"]])
def test_legacy_export_dashboards_complete_export_is_quiet(
    mocker: MockerFixture, app_context: None, tmp_path: Path, args: list[str]
) -> None:
    """A complete export prints nothing to stderr, with or without ``--strict``."""
    _mock_legacy_export(mocker, [])
    target = tmp_path / "dashboards.json"

    result = CliRunner().invoke(legacy_export_dashboards, ["-f", str(target), *args])

    assert result.exit_code == 0, result.exception
    assert result.stderr == ""
    assert target.exists()


@pytest.mark.parametrize(
    "key", ["native_filter_configuration", "chart_customization_config"]
)
def test_strict_legacy_export_refuses_view_target(
    session: Session, tmp_path: Path, key: str
) -> None:
    Dashboard.metadata.create_all(session.get_bind())
    dashboard: Dashboard = Dashboard(
        dashboard_title="Sales",
        json_metadata=json.dumps(
            {
                key: [
                    {
                        "id": "region",
                        "targets": [
                            {"datasourceType": "semantic_view", "datasetId": 7}
                        ],
                    }
                ]
            }
        ),
    )
    session.add(dashboard)
    session.flush()
    target: Path = tmp_path / "dashboards.json"
    result: Result = CliRunner().invoke(
        legacy_export_dashboards, ["-f", str(target), "--strict"]
    )

    assert result.exit_code == 1
    assert "semantic_view" in result.stderr
    assert "region" in result.stderr
    assert not target.exists()
