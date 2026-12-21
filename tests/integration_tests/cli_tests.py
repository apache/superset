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

import importlib
import logging
from collections.abc import Iterator
from pathlib import Path, PurePosixPath
from typing import Any
from unittest import mock
from zipfile import is_zipfile, ZipFile

import pytest
import yaml
from flask import current_app, g
from flask.ctx import AppContext
from freezegun import freeze_time
from sqlalchemy_utils.types.encrypted.encrypted_type import AesGcmEngine

import superset.cli.importexport
import superset.cli.thumbnails
import superset.cli.update
import superset.utils.encrypt
from superset import db
from superset.models.dashboard import Dashboard
from superset.utils import json
from tests.integration_tests.fixtures.birth_names_dashboard import (
    load_birth_names_dashboard_with_slices,  # noqa: F401
    load_birth_names_data,  # noqa: F401
)

logger = logging.getLogger(__name__)


def assert_cli_fails_properly(response, caplog):
    """
    Ensure that a CLI command fails according to a predefined behaviour.
    """
    # don't exit successfully
    assert response.exit_code != 0

    # end the logs with a record on an error
    assert caplog.records[-1].levelname == "ERROR"


@pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
def test_export_dashboards_versioned_export(app_context, fs):
    """
    Test that a ZIP file is exported.
    """
    # pylint: disable=reimported, redefined-outer-name
    import superset.cli.importexport  # noqa: F811

    # reload to define export_dashboards correctly based on the
    # feature flags
    importlib.reload(superset.cli.importexport)

    runner = current_app.test_cli_runner()
    with freeze_time("2021-01-01T00:00:00Z"):
        response = runner.invoke(superset.cli.importexport.export_dashboards, ())

    assert response.exit_code == 0
    assert Path("dashboard_export_20210101T000000.zip").exists()

    assert is_zipfile("dashboard_export_20210101T000000.zip")


@pytest.fixture
def restricted_export_assets(app_context: AppContext) -> Iterator[None]:
    """
    Dashboards and datasets of which "gamma" can only access some.

    "gamma" has no ``all_datasource_access``, so the assets it edits are the only
    ones it can see. It also edits three dashboards it can't fully export:

    - "cli export mixed": it can't read the chart, which is on the hidden dataset.
    - "cli export mixed dataset": it edits the chart, but can't read its dataset.
    - "cli export mixed annotation": it can read the chart and its dataset, but the
      chart's annotation source is the chart above.
    """
    from superset.connectors.sqla.models import SqlaTable
    from superset.extensions import security_manager
    from superset.models.slice import Slice
    from superset.utils.database import get_example_database
    from tests.integration_tests.base_tests import subjects_from_users

    gamma = subjects_from_users([security_manager.find_user("gamma")])
    database = get_example_database()
    hidden_dataset = SqlaTable(table_name="cli_export_hidden", database=database)
    visible_dataset = SqlaTable(
        table_name="cli_export_visible", database=database, editors=gamma
    )
    datasets = [visible_dataset, hidden_dataset]
    db.session.add_all(datasets)
    db.session.commit()

    hidden_chart = Slice(
        slice_name="cli export hidden chart",
        viz_type="table",
        datasource_type="table",
        datasource_id=hidden_dataset.id,
        params="{}",
    )
    shared_chart = Slice(
        slice_name="cli export shared chart",
        viz_type="table",
        datasource_type="table",
        datasource_id=hidden_dataset.id,
        params="{}",
        editors=gamma,
    )
    db.session.add(shared_chart)
    db.session.commit()
    annotated_chart = Slice(
        slice_name="cli export annotated chart",
        viz_type="line",
        datasource_type="table",
        datasource_id=visible_dataset.id,
        params=json.dumps(
            {"annotation_layers": [{"sourceType": "line", "value": shared_chart.id}]}
        ),
        editors=gamma,
    )
    assets = [
        Dashboard(dashboard_title="cli export visible", editors=gamma),
        Dashboard(dashboard_title="cli export hidden"),
        Dashboard(
            dashboard_title="cli export mixed", editors=gamma, slices=[hidden_chart]
        ),
        Dashboard(
            dashboard_title="cli export mixed dataset",
            editors=gamma,
            slices=[shared_chart],
        ),
        Dashboard(
            dashboard_title="cli export mixed annotation",
            editors=gamma,
            slices=[annotated_chart],
        ),
        hidden_chart,
        annotated_chart,
        shared_chart,
    ]
    db.session.add_all(assets)
    db.session.commit()

    yield

    for asset in [*assets, *datasets]:
        db.session.delete(db.session.merge(asset))
    db.session.commit()


def _exported_values(zip_path: Path, folder: str, key: str) -> list[str]:
    """Read ``key`` from every YAML file under ``folder`` in an export bundle."""
    with ZipFile(zip_path) as bundle:
        return [
            yaml.safe_load(bundle.read(name))[key]
            for name in bundle.namelist()
            if PurePosixPath(name).parts[1:2] == (folder,)
        ]


def _counted(items: list[str], noun: str) -> str:
    """Format a count the way the export commands print it."""
    return f"1 {noun}" if len(items) == 1 else f"{len(items)} {noun}s"


@pytest.mark.parametrize(
    "command_name,folder,key,visible,hidden,noun",
    [
        (
            "export_dashboards",
            "dashboards",
            "dashboard_title",
            {"cli export visible"},
            {
                "cli export hidden",
                "cli export mixed",
                "cli export mixed dataset",
                "cli export mixed annotation",
            },
            "dashboard",
        ),
        (
            "export_datasources",
            "datasets",
            "table_name",
            {"cli_export_visible"},
            {"cli_export_hidden"},
            "dataset",
        ),
    ],
)
@pytest.mark.usefixtures("restricted_export_assets")
def test_export_only_includes_what_the_user_can_access(
    tmp_path: Path,
    command_name: str,
    folder: str,
    key: str,
    visible: set[str],
    hidden: set[str],
    noun: str,
) -> None:
    """
    The export contains the assets the ``--username`` user can access, no more.

    A user who cannot access every dashboard or dataset still gets a successful
    export of the ones they can, while the default "admin" user keeps getting all
    of them. A dashboard the user can see but with a chart or dataset they can't
    read is left out rather than failing the export. The command says how many assets it
    exported and as which user.
    """
    command = getattr(superset.cli.importexport, command_name)
    runner = current_app.test_cli_runner()

    restricted_zip = tmp_path / "restricted.zip"
    response = runner.invoke(command, ("-u", "gamma", "-f", str(restricted_zip)))

    assert response.exit_code == 0, response.output
    exported = _exported_values(restricted_zip, folder, key)
    assert visible <= set(exported)
    assert not hidden & set(exported)
    assert f"Exported {_counted(exported, noun)} as gamma" in response.output

    admin_zip = tmp_path / "admin.zip"
    response = runner.invoke(command, ("-f", str(admin_zip)))

    assert response.exit_code == 0, response.output
    exported = _exported_values(admin_zip, folder, key)
    assert visible | hidden <= set(exported)
    assert f"Exported {_counted(exported, noun)} as admin" in response.output


@mock.patch(
    "superset.commands.dashboard.export.ExportDashboardsCommand.run",
    side_effect=Exception(),
)
def test_failing_export_dashboards_versioned_export(
    export_dashboards_command, app_context, fs, caplog
):
    """
    Test that failing to export ZIP file is done elegantly.
    """
    caplog.set_level(logging.DEBUG)

    # pylint: disable=reimported, redefined-outer-name
    import superset.cli.importexport  # noqa: F811

    # reload to define export_dashboards correctly based on the
    # feature flags
    importlib.reload(superset.cli.importexport)

    runner = current_app.test_cli_runner()
    with freeze_time("2021-01-01T00:00:00Z"):
        response = runner.invoke(superset.cli.importexport.export_dashboards, ())

    assert_cli_fails_properly(response, caplog)


@pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
def test_export_datasources_versioned_export(app_context, fs):
    """
    Test that a ZIP file is exported.
    """
    # pylint: disable=reimported, redefined-outer-name
    import superset.cli.importexport  # noqa: F811

    # reload to define export_dashboards correctly based on the
    # feature flags
    importlib.reload(superset.cli.importexport)

    runner = current_app.test_cli_runner()
    with freeze_time("2021-01-01T00:00:00Z"):
        response = runner.invoke(superset.cli.importexport.export_datasources, ())

    assert response.exit_code == 0
    assert Path("dataset_export_20210101T000000.zip").exists()

    assert is_zipfile("dataset_export_20210101T000000.zip")


@mock.patch(
    "superset.commands.dashboard.export.ExportDatasetsCommand.run",
    side_effect=Exception(),
)
def test_failing_export_datasources_versioned_export(
    export_dashboards_command, app_context, fs, caplog
):
    """
    Test that failing to export ZIP file is done elegantly.
    """
    # pylint: disable=reimported, redefined-outer-name
    import superset.cli.importexport  # noqa: F811

    # reload to define export_dashboards correctly based on the
    # feature flags
    importlib.reload(superset.cli.importexport)

    runner = current_app.test_cli_runner()
    with freeze_time("2021-01-01T00:00:00Z"):
        response = runner.invoke(superset.cli.importexport.export_datasources, ())

    assert_cli_fails_properly(response, caplog)


@mock.patch("superset.commands.dashboard.importers.dispatcher.ImportDashboardsCommand")
def test_import_dashboards_versioned_export(import_dashboards_command, app_context, fs):
    """
    Test that both ZIP and JSON can be imported.
    """
    # pylint: disable=reimported, redefined-outer-name
    import superset.cli.importexport  # noqa: F811

    # reload to define export_dashboards correctly based on the
    # feature flags
    importlib.reload(superset.cli.importexport)

    # write JSON file
    with open("dashboards.json", "w") as fp:
        fp.write('{"hello": "world"}')

    runner = current_app.test_cli_runner()
    response = runner.invoke(
        superset.cli.importexport.import_dashboards,
        ("-p", "dashboards.json", "-u", "admin"),
    )

    assert response.exit_code == 0
    expected_contents = {"dashboards.json": '{"hello": "world"}'}
    import_dashboards_command.assert_called_with(
        expected_contents,
        overwrite=True,
        overwrite_all=False,
        adjust_time_ranges=False,
        ignore_unknown_fields=False,
    )

    response = runner.invoke(
        superset.cli.importexport.import_dashboards,
        ("-p", "dashboards.json", "-u", "admin", "--adjust-time-ranges"),
    )

    assert response.exit_code == 0
    import_dashboards_command.assert_called_with(
        expected_contents,
        overwrite=True,
        overwrite_all=False,
        adjust_time_ranges=True,
        ignore_unknown_fields=False,
    )

    # write ZIP file
    with ZipFile("dashboards.zip", "w") as bundle:
        with bundle.open("dashboards/dashboard.yaml", "w") as fp:
            fp.write(b"hello: world")

    runner = current_app.test_cli_runner()
    response = runner.invoke(
        superset.cli.importexport.import_dashboards,
        ("-p", "dashboards.zip", "-u", "admin"),
    )

    assert response.exit_code == 0
    expected_contents = {"dashboard.yaml": "hello: world"}
    import_dashboards_command.assert_called_with(
        expected_contents,
        overwrite=True,
        overwrite_all=False,
        adjust_time_ranges=False,
        ignore_unknown_fields=False,
    )


@mock.patch("superset.commands.dashboard.importers.dispatcher.ImportDashboardsCommand")
def test_import_dashboards_ignore_unknown_fields(
    import_dashboards_command, app_context, fs
):
    """
    Test that --ignore-unknown-fields is passed through and skipped fields
    are printed.
    """
    # pylint: disable=reimported, redefined-outer-name
    import superset.cli.importexport  # noqa: F811

    importlib.reload(superset.cli.importexport)
    import_dashboards_command.return_value.warnings = ["databases/db.yaml: cluster"]

    with open("dashboards.json", "w") as fp:
        fp.write('{"hello": "world"}')

    runner = current_app.test_cli_runner()
    response = runner.invoke(
        superset.cli.importexport.import_dashboards,
        ("-p", "dashboards.json", "-u", "admin", "--ignore-unknown-fields"),
    )

    assert response.exit_code == 0
    import_dashboards_command.assert_called_with(
        {"dashboards.json": '{"hello": "world"}'},
        overwrite=True,
        overwrite_all=False,
        adjust_time_ranges=False,
        ignore_unknown_fields=True,
    )
    assert "databases/db.yaml: cluster" in response.output


@mock.patch("superset.examples.utils.load_configs_from_directory")
def test_import_directory_ignore_unknown_fields(
    load_configs_mock: mock.MagicMock,
    app_context: Any,
    fs: Any,
) -> None:
    """
    Test that import-directory passes --ignore-unknown-fields through and
    prints the skipped fields.
    """
    # pylint: disable=reimported, redefined-outer-name
    import superset.cli.importexport  # noqa: F811

    importlib.reload(superset.cli.importexport)
    load_configs_mock.return_value = ["databases/db.yaml: cluster"]

    fs.create_dir("/assets")
    fs.create_file("/assets/metadata.yaml", contents="version: 1.0.0\n")

    runner = current_app.test_cli_runner()
    with mock.patch.object(
        superset.cli.importexport, "security_manager", new_callable=mock.MagicMock
    ) as security_manager_mock:
        security_manager_mock.find_user.return_value = mock.MagicMock()
        response = runner.invoke(
            superset.cli.importexport.import_directory,
            ("/assets", "-u", "admin", "--ignore-unknown-fields"),
        )

    assert response.exit_code == 0
    assert load_configs_mock.call_args.kwargs["ignore_unknown_fields"] is True
    assert "databases/db.yaml: cluster" in response.output


@mock.patch(
    "superset.commands.dashboard.importers.dispatcher.ImportDashboardsCommand.run",
    side_effect=Exception(),
)
def test_failing_import_dashboards_versioned_export(
    import_dashboards_command, app_context, fs, caplog
):
    """
    Test that failing to import either ZIP and JSON is done elegantly.
    """
    # pylint: disable=reimported, redefined-outer-name
    import superset.cli.importexport  # noqa: F811

    # reload to define export_dashboards correctly based on the
    # feature flags
    importlib.reload(superset.cli.importexport)

    # write JSON file
    with open("dashboards.json", "w") as fp:
        fp.write('{"hello": "world"}')

    runner = current_app.test_cli_runner()
    response = runner.invoke(
        superset.cli.importexport.import_dashboards,
        ("-p", "dashboards.json", "-u", "admin"),
    )

    assert_cli_fails_properly(response, caplog)

    # write ZIP file
    with ZipFile("dashboards.zip", "w") as bundle:
        with bundle.open("dashboards/dashboard.yaml", "w") as fp:
            fp.write(b"hello: world")

    runner = current_app.test_cli_runner()
    response = runner.invoke(
        superset.cli.importexport.import_dashboards,
        ("-p", "dashboards.zip", "-u", "admin"),
    )

    assert_cli_fails_properly(response, caplog)


@mock.patch("superset.commands.dataset.importers.dispatcher.ImportDatasetsCommand")
def test_import_datasets_versioned_export(import_datasets_command, app_context, fs):
    """
    Test that both ZIP and YAML can be imported.
    """
    # pylint: disable=reimported, redefined-outer-name
    import superset.cli.importexport  # noqa: F811

    # reload to define export_datasets correctly based on the
    # feature flags
    importlib.reload(superset.cli.importexport)

    # write YAML file
    with open("datasets.yaml", "w") as fp:
        fp.write("hello: world")

    runner = current_app.test_cli_runner()
    response = runner.invoke(
        superset.cli.importexport.import_datasources, ("-p", "datasets.yaml")
    )

    assert response.exit_code == 0
    expected_contents = {"datasets.yaml": "hello: world"}
    import_datasets_command.assert_called_with(
        expected_contents, overwrite=True, ignore_unknown_fields=False
    )

    # write ZIP file
    with ZipFile("datasets.zip", "w") as bundle:
        with bundle.open("datasets/dataset.yaml", "w") as fp:
            fp.write(b"hello: world")

    runner = current_app.test_cli_runner()
    response = runner.invoke(
        superset.cli.importexport.import_datasources, ("-p", "datasets.zip")
    )

    assert response.exit_code == 0
    expected_contents = {"dataset.yaml": "hello: world"}
    import_datasets_command.assert_called_with(
        expected_contents, overwrite=True, ignore_unknown_fields=False
    )


@mock.patch(
    "superset.commands.dataset.importers.dispatcher.ImportDatasetsCommand.run",
    side_effect=Exception(),
)
def test_failing_import_datasets_versioned_export(
    import_datasets_command, app_context, fs, caplog
):
    """
    Test that failing to import either ZIP or YAML is done elegantly.
    """
    # pylint: disable=reimported, redefined-outer-name
    import superset.cli.importexport  # noqa: F811

    # reload to define export_datasets correctly based on the
    # feature flags
    importlib.reload(superset.cli.importexport)

    # write YAML file
    with open("datasets.yaml", "w") as fp:
        fp.write("hello: world")

    runner = current_app.test_cli_runner()
    response = runner.invoke(
        superset.cli.importexport.import_datasources, ("-p", "datasets.yaml")
    )

    assert_cli_fails_properly(response, caplog)

    # write ZIP file
    with ZipFile("datasets.zip", "w") as bundle:
        with bundle.open("datasets/dataset.yaml", "w") as fp:
            fp.write(b"hello: world")

    runner = current_app.test_cli_runner()
    response = runner.invoke(
        superset.cli.importexport.import_datasources, ("-p", "datasets.zip")
    )

    assert_cli_fails_properly(response, caplog)


@pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
@mock.patch("superset.tasks.thumbnails.cache_dashboard_thumbnail")
def test_compute_thumbnails(thumbnail_mock, app_context, fs):
    thumbnail_mock.return_value = None
    runner = current_app.test_cli_runner()
    dashboard = db.session.query(Dashboard).filter_by(slug="births").first()
    response = runner.invoke(
        superset.cli.thumbnails.compute_thumbnails,
        ["-d", "-i", dashboard.id],
    )

    thumbnail_mock.assert_called_with(None, dashboard.id, force=False)
    assert response.exit_code == 0


def test_re_encrypt_secrets_without_previous_key_is_noop(app_context):
    """
    When neither --previous_secret_key nor config.PREVIOUS_SECRET_KEY is set,
    the command should exit cleanly (0) rather than error out, so that
    scheduled re-encryption runs don't start failing after a successful
    rotation is complete.
    """
    current_app.config.pop("PREVIOUS_SECRET_KEY", None)
    runner = current_app.test_cli_runner()
    with mock.patch.object(superset.cli.update.SecretsMigrator, "run") as run_mock:
        response = runner.invoke(superset.cli.update.re_encrypt_secrets, [])

    assert response.exit_code == 0
    assert "nothing to re-encrypt" in response.output.lower()
    run_mock.assert_not_called()


def test_re_encrypt_secrets_failure_exits_nonzero(app_context):
    """
    When re-encryption fails for any field, SecretsMigrator.run raises to
    trigger rollback. The CLI must surface that as a non-zero exit with a
    clear error message — not as an uncaught exception.
    """
    runner = current_app.test_cli_runner()
    with mock.patch.object(
        superset.cli.update.SecretsMigrator,
        "run",
        side_effect=Exception("Re-encryption failed for 2 value(s)"),
    ):
        response = runner.invoke(
            superset.cli.update.re_encrypt_secrets,
            ["--previous_secret_key", "old-key"],
        )

    assert response.exit_code == 1
    assert "Re-encryption failed" in response.output
    # The failure path must be handled by the CLI, not leaked as an
    # uncaught exception.
    assert response.exception is None or isinstance(response.exception, SystemExit)


def test_re_encrypt_secrets_engine_option_invokes_migrator(
    app_context: AppContext,
) -> None:
    """
    When --engine is provided, the CLI must resolve the engine name to the
    correct engine class and pass it to SecretsMigrator as target_engine.
    """
    current_app.config.pop("PREVIOUS_SECRET_KEY", None)
    runner = current_app.test_cli_runner()
    with mock.patch.object(
        superset.cli.update,
        "SecretsMigrator",
    ) as migrator_mock:
        migrator_mock.return_value.run.return_value = (
            superset.utils.encrypt.ReEncryptStats()
        )
        response = runner.invoke(
            superset.cli.update.re_encrypt_secrets,
            ["--engine", "aes-gcm"],
        )

    assert response.exit_code == 0
    call_kwargs = migrator_mock.call_args.kwargs
    assert call_kwargs.get("target_engine") is AesGcmEngine
    assert call_kwargs.get("previous_secret_key") is None


def test_re_encrypt_secrets_engine_option_case_insensitive(
    app_context: AppContext,
) -> None:
    """
    The --engine option must be case-insensitive per
    click.Choice(..., case_sensitive=False).
    """
    current_app.config.pop("PREVIOUS_SECRET_KEY", None)
    runner = current_app.test_cli_runner()
    with mock.patch.object(
        superset.cli.update,
        "SecretsMigrator",
    ) as migrator_mock:
        migrator_mock.return_value.run.return_value = (
            superset.utils.encrypt.ReEncryptStats()
        )
        response = runner.invoke(
            superset.cli.update.re_encrypt_secrets,
            ["--engine", "AES-GCM"],
        )

    assert response.exit_code == 0
    assert migrator_mock.call_args.kwargs.get("target_engine") is AesGcmEngine


def test_re_encrypt_secrets_combined_key_rotation_and_engine(
    app_context: AppContext,
) -> None:
    """
    --previous_secret_key and --engine combine in a single run: the migrator
    must receive both the previous key (for decryption) and the target engine
    (for re-encryption). This is the mode most likely to regress, since the
    single-option tests each pin only the other's variable.
    """
    current_app.config.pop("PREVIOUS_SECRET_KEY", None)
    runner = current_app.test_cli_runner()
    with mock.patch.object(
        superset.cli.update,
        "SecretsMigrator",
    ) as migrator_mock:
        migrator_mock.return_value.run.return_value = (
            superset.utils.encrypt.ReEncryptStats()
        )
        response = runner.invoke(
            superset.cli.update.re_encrypt_secrets,
            ["--previous_secret_key", "old-key", "--engine", "aes-gcm"],
        )

    assert response.exit_code == 0
    call_kwargs = migrator_mock.call_args.kwargs
    assert call_kwargs.get("target_engine") is AesGcmEngine
    assert call_kwargs.get("previous_secret_key") == "old-key"


def test_re_encrypt_secrets_engine_option_invalid_raises_usage(
    app_context: AppContext,
) -> None:
    """
    An unrecognized engine name must produce a click usage error, not a
    traceback or silent failure.
    """
    runner = current_app.test_cli_runner()
    response = runner.invoke(
        superset.cli.update.re_encrypt_secrets,
        ["--engine", "nonexistent-engine"],
    )

    assert response.exit_code != 0
    assert "Invalid value" in response.output or "Usage:" in response.output
    assert "aes" in response.output or "aes-gcm" in response.output


@mock.patch("superset.examples.utils.load_configs_from_directory")
def test_import_directory(
    load_configs_mock: mock.MagicMock,
    app_context: Any,
    fs: Any,
) -> None:
    """
    Test that import-directory calls load_configs_from_directory with the
    correct arguments and assigns assets to the specified user.
    """
    # pylint: disable=reimported, redefined-outer-name
    import superset.cli.importexport  # noqa: F811

    importlib.reload(superset.cli.importexport)

    fake_user = mock.MagicMock()
    fake_user.username = "admin"

    captured_user: list[Any] = []

    def capture_g_user(**kwargs: Any) -> list[str]:
        """Capture g.user at call time to verify override_user is active."""
        captured_user.append(g.user)
        return []

    load_configs_mock.side_effect = capture_g_user

    fs.create_dir("/assets")
    fs.create_file("/assets/metadata.yaml", contents="version: 1.0.0\n")

    runner = current_app.test_cli_runner()
    with mock.patch.object(
        superset.cli.importexport, "security_manager", new_callable=mock.MagicMock
    ) as security_manager_mock:
        security_manager_mock.find_user.return_value = fake_user
        response = runner.invoke(
            superset.cli.importexport.import_directory,
            ("/assets", "-u", "admin"),
        )

    assert response.exit_code == 0
    security_manager_mock.find_user.assert_called_once_with(username="admin")
    load_configs_mock.assert_called_once()
    call_kwargs = load_configs_mock.call_args
    assert str(call_kwargs.kwargs["root"]) == "/assets"
    assert call_kwargs.kwargs["overwrite"] is False
    assert call_kwargs.kwargs["force_data"] is False
    assert call_kwargs.kwargs["ignore_unknown_fields"] is False
    assert captured_user[0] is fake_user


def test_import_directory_unknown_user(
    app_context: Any,
    fs: Any,
) -> None:
    """
    Test that import-directory fails fast with a clear error when the
    specified user does not exist.
    """
    # pylint: disable=reimported, redefined-outer-name
    import superset.cli.importexport  # noqa: F811

    importlib.reload(superset.cli.importexport)

    fs.create_dir("/assets")
    fs.create_file("/assets/metadata.yaml", contents="version: 1.0.0\n")

    runner = current_app.test_cli_runner()
    with mock.patch.object(
        superset.cli.importexport, "security_manager", new_callable=mock.MagicMock
    ) as security_manager_mock:
        security_manager_mock.find_user.return_value = None
        response = runner.invoke(
            superset.cli.importexport.import_directory,
            ("/assets", "-u", "nonexistent"),
        )

    assert response.exit_code != 0
    assert "nonexistent" in response.output


@mock.patch(
    "superset.examples.utils.load_configs_from_directory",
    side_effect=Exception("import failed"),
)
def test_failing_import_directory(
    load_configs_mock: mock.MagicMock,
    app_context: Any,
    fs: Any,
    caplog: Any,
) -> None:
    """
    Test that a failure in import-directory is handled gracefully.
    """
    # pylint: disable=reimported, redefined-outer-name
    import superset.cli.importexport  # noqa: F811

    importlib.reload(superset.cli.importexport)

    fake_user = mock.MagicMock()

    fs.create_dir("/assets")
    fs.create_file("/assets/metadata.yaml", contents="version: 1.0.0\n")

    runner = current_app.test_cli_runner()
    with mock.patch.object(
        superset.cli.importexport, "security_manager", new_callable=mock.MagicMock
    ) as security_manager_mock:
        security_manager_mock.find_user.return_value = fake_user
        response = runner.invoke(
            superset.cli.importexport.import_directory,
            ("/assets", "-u", "admin"),
        )

    assert_cli_fails_properly(response, caplog)


@pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
def test_backfill_query_context_fills_only_null_contexts(app_context):
    """
    ``backfill-query-context`` synthesizes a context for charts that have none,
    binds it to the chart's own id/datasource, and leaves charts that already
    have a context untouched (#33615).

    Runs with ``--batch-size 1`` across THREE null-context charts so the
    id-snapshot paging and per-batch commit (which replaced the PostgreSQL-unsafe
    ``yield_per`` streaming) are exercised across more than one batch (#33615
    review).
    """
    import superset.cli.charts  # noqa: F811
    from superset.connectors.sqla.models import SqlaTable
    from superset.models.slice import Slice
    from superset.utils import json

    table = db.session.query(SqlaTable).filter_by(table_name="birth_names").one()
    # Capture the id now: the command commits (expiring instances) and expunges,
    # so ``table`` is detached by the time the assertions run.
    table_id = table.id

    null_names = [f"qc-backfill-null-{i}" for i in range(3)]
    null_charts = [
        Slice(
            slice_name=name,
            viz_type="table",
            datasource_type="table",
            datasource_id=table.id,
            params=json.dumps(
                {
                    "viz_type": "table",
                    "metrics": ["count"],
                    "datasource": f"{table.id}__table",
                }
            ),
            query_context=None,
        )
        for name in null_names
    ]
    kept_chart = Slice(
        slice_name="qc-backfill-existing",
        viz_type="table",
        datasource_type="table",
        datasource_id=table.id,
        params=json.dumps({"viz_type": "table", "metrics": ["count"]}),
        query_context='{"existing": true}',
    )
    db.session.add_all([*null_charts, kept_chart])
    db.session.commit()

    try:
        runner = current_app.test_cli_runner()
        response = runner.invoke(
            superset.cli.charts.backfill_query_context, ("--batch-size", "1")
        )

        assert response.exit_code == 0, response.output

        # The command commits each batch and detaches the charts it processed to
        # keep memory bounded, so the instances created above are no longer
        # attached to this session. Re-load from the committed state rather than
        # refreshing the expunged instances (which raises "not persistent within
        # this Session").
        for name in null_names:
            chart = db.session.query(Slice).filter_by(slice_name=name).one()
            # Every null chart across all three batches gained a context ...
            assert chart.query_context is not None, name
            context = json.loads(chart.query_context)
            datasource = context["datasource"]
            datasource_id = (
                datasource["id"]
                if isinstance(datasource, dict)
                else int(str(datasource).split("__")[0])
            )
            # ... bound to its own datasource ...
            assert datasource_id == table_id, name
            # ... and to its own id so the read path resolves this chart.
            assert context["form_data"]["slice_id"] == chart.id, name

        # The chart that already had a context is left untouched.
        kept_chart = (
            db.session.query(Slice).filter_by(slice_name="qc-backfill-existing").one()
        )
        assert kept_chart.query_context == '{"existing": true}'
    finally:
        for name in (*null_names, "qc-backfill-existing"):
            chart = db.session.query(Slice).filter_by(slice_name=name).one_or_none()
            if chart is not None:
                db.session.delete(chart)
        db.session.commit()


@pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
def test_backfill_query_context_dry_run_writes_nothing(app_context):
    """
    ``--dry-run`` reports what it *would* change but writes nothing (#33615
    review). A derivable NULL-context chart stays NULL and the summary is the
    ``[dry-run] would update`` variant. Without this, deleting the two
    ``if not dry_run`` guards in ``backfill_query_context`` would pass unnoticed
    while a dry run silently wrote contexts.
    """
    import superset.cli.charts  # noqa: F811
    from superset.connectors.sqla.models import SqlaTable
    from superset.models.slice import Slice
    from superset.utils import json

    table = db.session.query(SqlaTable).filter_by(table_name="birth_names").one()
    chart = Slice(
        slice_name="qc-backfill-dryrun",
        viz_type="table",
        datasource_type="table",
        datasource_id=table.id,
        params=json.dumps(
            {
                "viz_type": "table",
                "metrics": ["count"],
                "datasource": f"{table.id}__table",
            }
        ),
        query_context=None,
    )
    db.session.add(chart)
    db.session.commit()

    try:
        runner = current_app.test_cli_runner()
        response = runner.invoke(
            superset.cli.charts.backfill_query_context, ("--dry-run",)
        )

        assert response.exit_code == 0, response.output
        assert "[dry-run] would update" in response.output

        # Re-load from the committed state (the command expunges what it touched).
        reloaded = (
            db.session.query(Slice).filter_by(slice_name="qc-backfill-dryrun").one()
        )
        assert reloaded.query_context is None
    finally:
        chart = (
            db.session.query(Slice)
            .filter_by(slice_name="qc-backfill-dryrun")
            .one_or_none()
        )
        if chart is not None:
            db.session.delete(chart)
        db.session.commit()


@pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
def test_backfill_query_context_isolates_per_chart_errors(app_context):
    """
    A single malformed chart must not abort the whole backfill (#33615 review).

    With ``--batch-size 1`` a chart whose ``params`` is invalid JSON lands in its
    own batch ahead of a valid NULL-context chart. The per-chart ``except`` counts
    it as an error and the run continues, so the bad chart stays NULL, the valid
    one is filled, and the summary reports ``errors 1``. Deleting that handler
    would abort on the bad chart with a traceback and leave the valid one
    untouched.
    """
    import superset.cli.charts  # noqa: F811
    from superset.connectors.sqla.models import SqlaTable
    from superset.models.slice import Slice
    from superset.utils import json

    table = db.session.query(SqlaTable).filter_by(table_name="birth_names").one()

    bad_chart = Slice(
        slice_name="qc-backfill-bad",
        viz_type="table",
        datasource_type="table",
        datasource_id=table.id,
        params="{not valid json",
        query_context=None,
    )
    good_chart = Slice(
        slice_name="qc-backfill-good",
        viz_type="table",
        datasource_type="table",
        datasource_id=table.id,
        params=json.dumps(
            {
                "viz_type": "table",
                "metrics": ["count"],
                "datasource": f"{table.id}__table",
            }
        ),
        query_context=None,
    )
    db.session.add_all([bad_chart, good_chart])
    db.session.commit()

    try:
        runner = current_app.test_cli_runner()
        response = runner.invoke(
            superset.cli.charts.backfill_query_context, ("--batch-size", "1")
        )

        assert response.exit_code == 0, response.output
        assert "errors 1." in response.output

        bad = db.session.query(Slice).filter_by(slice_name="qc-backfill-bad").one()
        good = db.session.query(Slice).filter_by(slice_name="qc-backfill-good").one()
        # The malformed chart raised, was counted, and was left untouched ...
        assert bad.query_context is None
        # ... while the valid chart in a later batch was still filled.
        assert good.query_context is not None
    finally:
        for name in ("qc-backfill-bad", "qc-backfill-good"):
            chart = db.session.query(Slice).filter_by(slice_name=name).one_or_none()
            if chart is not None:
                db.session.delete(chart)
        db.session.commit()
