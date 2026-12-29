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
import logging
import sys
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import Any, Optional
from zipfile import is_zipfile, ZipFile

import click
import yaml
from flask import g
from flask.cli import with_appcontext

from superset import security_manager
from superset.utils.core import override_user, write_zip_entry

logger = logging.getLogger(__name__)


OVERWRITE_ALL_PROMPT = (
    "--overwrite-all overwrites the charts, datasets, databases and annotation "
    "layers in the file, and deletes dataset columns, metrics and annotations "
    "missing from the file. Continue?"
)


def _stdin_is_interactive() -> bool:
    """Whether a person can answer a prompt: stdin is a terminal."""
    # sys.stdin is None when the process starts with stdin closed.
    return sys.stdin is not None and sys.stdin.isatty()


def _plural(count: int, noun: str) -> str:
    return f"{count} {noun}" if count == 1 else f"{count} {noun}s"


def _can_export_charts(charts: list[Any]) -> bool:
    """
    Whether a related export of ``charts`` finds everything it looks up for the
    current user: the charts, the annotation source charts the user can read, and
    the datasets of both.

    An annotation source chart the user can't read doesn't count against the
    charts: the export leaves that annotation layer out and logs a warning.

    A chart can be shared with a user who can't read its dataset, so the datasets
    are checked separately, with the lookup the dataset export makes.
    """
    # pylint: disable=import-outside-toplevel
    from superset.commands.chart.export import ExportChartsCommand, find_chart_dataset
    from superset.daos.chart import ChartDAO
    from superset.daos.dataset import DatasetDAO

    chart_ids = ExportChartsCommand.chart_ids_with_annotation_sources(charts)
    readable_charts = ChartDAO.find_by_ids(chart_ids)
    if len(readable_charts) != len(chart_ids):
        return False
    dataset_ids = {
        dataset.id
        for chart in readable_charts
        if (dataset := find_chart_dataset(chart))
    }
    readable_datasets = DatasetDAO.find_by_ids(
        sorted(dataset_ids), skip_visibility_filter=True
    )
    return len(readable_datasets) == len(dataset_ids)


def _exportable_dashboard_ids(dashboards: list[Any], username: str) -> list[int]:
    """
    Return the IDs of the dashboards whose charts and datasets the current user
    can all read.

    Exporting a dashboard exports its charts and their datasets too, and fails
    when any of them is not found for the current user, which would end the whole
    export. Those dashboards are left out and logged instead.
    """
    dashboard_ids = []
    for dashboard in dashboards:
        if not _can_export_charts(dashboard.slices):
            logger.warning(
                "Skipping dashboard %r (id %s): user %s can't access all of its "
                "charts and their datasets",
                dashboard.dashboard_title,
                dashboard.id,
                username,
            )
            continue
        dashboard_ids.append(dashboard.id)
    return dashboard_ids


def _error_lines(errors: Any, path: str = "") -> Iterator[str]:
    if isinstance(errors, dict):
        for key, value in errors.items():
            yield from _error_lines(value, f"{path}.{key}" if path else str(key))
    elif isinstance(errors, list) and all(isinstance(item, str) for item in errors):
        yield f"{path}: {' '.join(errors)}"
    elif isinstance(errors, list):
        for item in errors:
            yield from _error_lines(item, path)
    else:
        yield f"{path}: {errors}"


def _echo_refusal(ex: Exception) -> bool:
    """
    Print why an import was refused, with each field error on its own line, or
    the exception's ``cli_hint`` when it has one. Returns False for an exception
    that isn't a validation refusal.
    """
    # pylint: disable=import-outside-toplevel
    from superset.commands.exceptions import CommandInvalidError

    if not isinstance(ex, CommandInvalidError):
        return False
    click.secho(str(ex), fg="red", err=True)
    if hint := getattr(ex, "cli_hint", None):
        click.echo(hint, err=True)
        return True
    for line in _error_lines(ex.normalized_messages()):
        click.echo(f"  {line}", err=True)
    return True


ignore_unknown_fields_option = click.option(
    "--ignore-unknown-fields",
    is_flag=True,
    help=(
        "Skip fields this Superset version doesn't recognise (e.g. from an "
        "export made by another version) instead of failing the import"
    ),
)


def _echo_import_warnings(warnings: list[str]) -> None:
    """Print the fields an import skipped, and other warnings it returned."""
    if not warnings:
        return
    click.secho(
        "Imported with warnings. Fields listed by file name were not recognised by "
        "this Superset version and were skipped:",
        fg="yellow",
    )
    for warning in warnings:
        click.echo(f"  {warning}")


@click.command()
@with_appcontext
@click.argument("directory")
@click.option(
    "--overwrite",
    "-o",
    is_flag=True,
    help="Overwriting existing metadata definitions",
)
@click.option(
    "--force",
    "-f",
    is_flag=True,
    help="Force load data even if table already exists",
)
@click.option(
    "--username",
    "-u",
    required=False,
    default="admin",
    help="Specify the user name to assign imported assets to",
)
@ignore_unknown_fields_option
def import_directory(
    directory: str,
    overwrite: bool,
    force: bool,
    username: Optional[str],
    ignore_unknown_fields: bool,
) -> None:
    """Imports configs from a given directory"""
    # pylint: disable=import-outside-toplevel
    from superset.examples.utils import load_configs_from_directory

    user = security_manager.find_user(username=username)
    if user is None:
        raise click.BadParameter(
            f"User '{username}' not found.", param_hint="'--username'"
        )
    with override_user(user=user):
        try:
            warnings = load_configs_from_directory(
                root=Path(directory),
                overwrite=overwrite,
                force_data=force,
                ignore_unknown_fields=ignore_unknown_fields,
            )
        except Exception:  # pylint: disable=broad-except
            logger.exception(
                "There was an error when importing the directory, please check "
                "the exception traceback in the log"
            )
            sys.exit(1)
        _echo_import_warnings(warnings)


@click.command()
@with_appcontext
@click.option(
    "--dashboard-file",
    "-f",
    help="Specify the file to export to",
)
@click.option(
    "--username",
    "-u",
    required=False,
    default="admin",
    help=(
        "Specify the user name to export dashboards as. Only dashboards this user "
        "can access, along with all of their charts and datasets, are exported"
    ),
)
def export_dashboards(
    dashboard_file: Optional[str] = None, username: str = "admin"
) -> None:
    """Export dashboards to ZIP file"""
    # pylint: disable=import-outside-toplevel
    from superset.commands.dashboard.export import ExportDashboardsCommand
    from superset.daos.dashboard import DashboardDAO

    user = security_manager.find_user(username=username)
    if user is None:
        raise click.BadParameter(
            f"User '{username}' not found.", param_hint="'--username'"
        )
    with override_user(user=user):
        dashboards = DashboardDAO.find_all()
        dashboard_ids = _exportable_dashboard_ids(dashboards, username)
        timestamp = datetime.now().strftime("%Y%m%dT%H%M%S")
        root = f"dashboard_export_{timestamp}"
        dashboard_file = dashboard_file or f"{root}.zip"

        try:
            with ZipFile(dashboard_file, "w") as bundle:
                for file_name, file_content in ExportDashboardsCommand(
                    dashboard_ids
                ).run():
                    write_zip_entry(
                        bundle, f"{root}/{file_name}", file_content().encode()
                    )
        except Exception:  # pylint: disable=broad-except
            logger.exception(
                "There was an error when exporting the dashboards, please check "
                "the exception traceback in the log"
            )
            sys.exit(1)

    click.echo(
        f"Exported {_plural(len(dashboard_ids), 'dashboard')} as {username} "
        f"to {dashboard_file}"
    )
    if skipped := len(dashboards) - len(dashboard_ids):
        click.echo(
            f"Skipped {_plural(skipped, 'dashboard')} {username} can see, but with "
            f"charts or datasets {username} can't access"
        )


@click.command()
@with_appcontext
@click.option(
    "--datasource-file",
    "-f",
    help="Specify the file to export to",
)
@click.option(
    "--username",
    "-u",
    required=False,
    default="admin",
    help=(
        "Specify the user name to export datasources as. Only datasources this user "
        "can access are exported"
    ),
)
def export_datasources(
    datasource_file: Optional[str] = None, username: str = "admin"
) -> None:
    """Export datasources to ZIP file"""
    # pylint: disable=import-outside-toplevel
    from superset.commands.dataset.export import ExportDatasetsCommand
    from superset.daos.dataset import DatasetDAO

    user = security_manager.find_user(username=username)
    if user is None:
        raise click.BadParameter(
            f"User '{username}' not found.", param_hint="'--username'"
        )
    with override_user(user=user):
        dataset_ids = [dataset.id for dataset in DatasetDAO.find_all()]
        timestamp = datetime.now().strftime("%Y%m%dT%H%M%S")
        root = f"dataset_export_{timestamp}"
        datasource_file = datasource_file or f"{root}.zip"

        try:
            with ZipFile(datasource_file, "w") as bundle:
                for file_name, file_content in ExportDatasetsCommand(dataset_ids).run():
                    write_zip_entry(
                        bundle, f"{root}/{file_name}", file_content().encode()
                    )
        except Exception:  # pylint: disable=broad-except
            logger.exception(
                "There was an error when exporting the datasets, please check "
                "the exception traceback in the log"
            )
            sys.exit(1)

    click.echo(
        f"Exported {_plural(len(dataset_ids), 'dataset')} as {username} "
        f"to {datasource_file}"
    )


@click.command()
@with_appcontext
@click.option(
    "--path",
    "-p",
    required=True,
    help="Path to a single ZIP file",
)
@click.option(
    "--username",
    "-u",
    required=True,
    help="Specify the user name to assign dashboards to",
)
@click.option(
    "--adjust-time-ranges",
    is_flag=True,
    default=False,
    help="Apply the changes the dashboards' time ranges need to fit the time "
    "range limits",
)
@click.option(
    "--overwrite-all",
    is_flag=True,
    default=False,
    help="Also overwrite the charts, datasets, databases and annotation layers "
    "in the file, not only the dashboards. Dataset columns, metrics and "
    "annotations missing from the file are deleted. Asks to confirm when run in "
    "a terminal; pass --yes to skip the question",
)
@click.option(
    "--yes",
    "-y",
    is_flag=True,
    default=False,
    help="Don't ask to confirm --overwrite-all",
)
@ignore_unknown_fields_option
def import_dashboards(  # pylint: disable=too-many-arguments
    path: str,
    username: Optional[str],
    ignore_unknown_fields: bool,
    adjust_time_ranges: bool = False,
    overwrite_all: bool = False,
    yes: bool = False,
) -> None:
    """Import dashboards from ZIP file"""
    # pylint: disable=import-outside-toplevel
    from superset.commands.dashboard.importers.dispatcher import ImportDashboardsCommand
    from superset.commands.importers.v1.utils import get_contents_from_bundle

    # Only ask when someone can answer: a script without a terminal keeps
    # working as before.
    if overwrite_all and not yes and _stdin_is_interactive():
        click.confirm(OVERWRITE_ALL_PROMPT, abort=True)

    if username is not None:
        g.user = security_manager.find_user(username=username)
    if is_zipfile(path):
        with ZipFile(path) as bundle:
            contents = get_contents_from_bundle(bundle)
    else:
        with open(path) as file:
            contents = {path: file.read()}
    command = ImportDashboardsCommand(
        contents,
        overwrite=True,
        overwrite_all=overwrite_all,
        adjust_time_ranges=adjust_time_ranges,
        ignore_unknown_fields=ignore_unknown_fields,
    )
    try:
        command.run()
    except Exception as ex:  # pylint: disable=broad-except
        if not _echo_refusal(ex):
            logger.exception(
                "There was an error when importing the dashboards(s), please check "
                "the exception traceback in the log"
            )
        sys.exit(1)
    _echo_import_warnings(command.warnings)


@click.command()
@with_appcontext
@click.option(
    "--path",
    "-p",
    help="Path to a single ZIP file",
)
@click.option(
    "--username",
    "-u",
    required=False,
    default="admin",
    help="Specify the user name to assign datasources to",
)
@ignore_unknown_fields_option
def import_datasources(
    path: str, username: Optional[str] = "admin", ignore_unknown_fields: bool = False
) -> None:
    """Import datasources from ZIP file"""
    # pylint: disable=import-outside-toplevel
    from superset.commands.dataset.importers.dispatcher import ImportDatasetsCommand
    from superset.commands.importers.v1.utils import get_contents_from_bundle

    with override_user(user=security_manager.find_user(username=username)):
        if is_zipfile(path):
            with ZipFile(path) as bundle:
                contents = get_contents_from_bundle(bundle)
        else:
            with open(path) as file:
                contents = {path: file.read()}
        command = ImportDatasetsCommand(
            contents, overwrite=True, ignore_unknown_fields=ignore_unknown_fields
        )
        try:
            command.run()
        except Exception as ex:  # pylint: disable=broad-except
            if not _echo_refusal(ex):
                logger.exception(
                    "There was an error when importing the dataset(s), please check "
                    "the exception traceback in the log"
                )
            sys.exit(1)
        _echo_import_warnings(command.warnings)


@click.command()
@with_appcontext
@click.option(
    "--dashboard-file",
    "-f",
    default=None,
    help="Specify the file to export to",
)
@click.option(
    "--print_stdout",
    "-p",
    is_flag=True,
    default=False,
    help="Print JSON to stdout",
)
@click.option(
    "--strict",
    is_flag=True,
    default=False,
    help="Exit with an error, writing nothing, if part of a dashboard is left out",
)
def legacy_export_dashboards(
    dashboard_file: Optional[str], print_stdout: bool = False, strict: bool = False
) -> None:
    """Export dashboards to JSON"""
    # pylint: disable=import-outside-toplevel
    from superset.utils import dashboard_import_export

    skipped: list[str] = []
    data = dashboard_import_export.export_dashboards(skipped)
    if skipped:
        # stderr, as stdout may carry the export itself
        parts = "1 part was" if len(skipped) == 1 else f"{len(skipped)} parts were"
        click.secho(
            f"The export is incomplete: {parts} left out",
            fg="red" if strict else "yellow",
            err=True,
        )
        for line in skipped:
            click.echo(f"  {line}", err=True)
        if strict:
            sys.exit(1)
    if print_stdout or not dashboard_file:
        print(data)
    if dashboard_file:
        logger.info("Exporting dashboards to %s", dashboard_file)
        with open(dashboard_file, "w") as data_stream:
            data_stream.write(data)


@click.command()
@with_appcontext
@click.option(
    "--datasource-file",
    "-f",
    default=None,
    help="Specify the file to export to",
)
@click.option(
    "--print_stdout",
    "-p",
    is_flag=True,
    default=False,
    help="Print YAML to stdout",
)
@click.option(
    "--back-references",
    "-b",
    is_flag=True,
    default=False,
    help="Include parent back references",
)
@click.option(
    "--include-defaults",
    "-d",
    is_flag=True,
    default=False,
    help="Include fields containing defaults",
)
def legacy_export_datasources(
    datasource_file: Optional[str],
    print_stdout: bool = False,
    back_references: bool = False,
    include_defaults: bool = False,
) -> None:
    """Export datasources to YAML"""
    # pylint: disable=import-outside-toplevel
    from superset.utils import dict_import_export

    data = dict_import_export.export_to_dict(
        recursive=True,
        back_references=back_references,
        include_defaults=include_defaults,
    )
    if print_stdout or not datasource_file:
        yaml.safe_dump(data, sys.stdout, default_flow_style=False)
    if datasource_file:
        logger.info("Exporting datasources to %s", datasource_file)
        with open(datasource_file, "w") as data_stream:
            yaml.safe_dump(data, data_stream, default_flow_style=False)


@click.command()
@with_appcontext
@click.option(
    "--path",
    "-p",
    help="Path to a single JSON file or path containing multiple JSON "
    "files to import (*.json)",
)
@click.option(
    "--recursive",
    "-r",
    is_flag=True,
    default=False,
    help="recursively search the path for json files",
)
@click.option(
    "--username",
    "-u",
    default=None,
    help="Specify the user name to assign dashboards to",
)
@click.option(
    "--adjust-time-ranges",
    is_flag=True,
    default=False,
    help="Apply the changes the dashboards' time ranges need to fit the time "
    "range limits",
)
def legacy_import_dashboards(
    path: str, recursive: bool, username: str, adjust_time_ranges: bool = False
) -> None:
    """Import dashboards from JSON file"""
    # pylint: disable=import-outside-toplevel
    from superset.commands.dashboard.importers.v0 import ImportDashboardsCommand

    path_object = Path(path)
    files: list[Path] = []
    if path_object.is_file():
        files.append(path_object)
    elif path_object.exists() and not recursive:
        files.extend(path_object.glob("*.json"))
    elif path_object.exists() and recursive:
        files.extend(path_object.rglob("*.json"))
    if username is not None:
        g.user = security_manager.find_user(username=username)
    contents = {}
    for path_ in files:
        with open(path_) as file:
            contents[path_.name] = file.read()
    try:
        ImportDashboardsCommand(contents, adjust_time_ranges=adjust_time_ranges).run()
    except Exception as ex:  # pylint: disable=broad-except
        if not _echo_refusal(ex):
            logger.exception("Error when importing dashboard")
        sys.exit(1)


@click.command()
@with_appcontext
@click.option(
    "--path",
    "-p",
    help="Path to a single YAML file or path containing multiple YAML "
    "files to import (*.yaml or *.yml)",
)
@click.option(
    "--sync",
    "-s",
    "sync",
    default="",
    help="comma separated list of element types to synchronize "
    'e.g. "metrics,columns" deletes metrics and columns in the DB '
    "that are not specified in the YAML file",
)
@click.option(
    "--recursive",
    "-r",
    is_flag=True,
    default=False,
    help="recursively search the path for yaml files",
)
def legacy_import_datasources(path: str, sync: str, recursive: bool) -> None:
    """Import datasources from YAML"""
    # pylint: disable=import-outside-toplevel
    from superset.commands.dataset.importers.v0 import ImportDatasetsCommand

    sync_array = sync.split(",")
    sync_columns = "columns" in sync_array
    sync_metrics = "metrics" in sync_array

    path_object = Path(path)
    files: list[Path] = []
    if path_object.is_file():
        files.append(path_object)
    elif path_object.exists() and not recursive:
        files.extend(path_object.glob("*.yaml"))
        files.extend(path_object.glob("*.yml"))
    elif path_object.exists() and recursive:
        files.extend(path_object.rglob("*.yaml"))
        files.extend(path_object.rglob("*.yml"))
    contents = {}
    for path_ in files:
        with open(path_) as file:
            contents[path_.name] = file.read()
    try:
        ImportDatasetsCommand(
            contents, sync_columns=sync_columns, sync_metrics=sync_metrics
        ).run()
    except Exception as ex:  # pylint: disable=broad-except
        if not _echo_refusal(ex):
            logger.exception("Error when importing dataset")
        sys.exit(1)


@click.command()
@with_appcontext
@click.option(
    "--back-references",
    "-b",
    is_flag=True,
    default=False,
    help="Include parent back references",
)
def legacy_export_datasource_schema(back_references: bool) -> None:
    """Export datasource YAML schema to stdout"""
    # pylint: disable=import-outside-toplevel
    from superset.utils import dict_import_export

    data = dict_import_export.export_schema_to_dict(back_references=back_references)
    yaml.safe_dump(data, sys.stdout, default_flow_style=False)
