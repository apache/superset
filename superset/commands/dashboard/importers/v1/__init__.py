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
from dataclasses import replace
from typing import Any

from flask_babel import gettext as _
from marshmallow import Schema, ValidationError
from sqlalchemy.orm import Session  # noqa: F401
from sqlalchemy.sql import select

from superset import db
from superset.annotation_layers.schemas import ImportV1AnnotationLayerSchema
from superset.charts.schemas import ImportV1ChartSchema
from superset.commands.annotation_layer.importers.v1.utils import (
    import_annotation_layer,
)
from superset.commands.chart.importers.v1.utils import (
    get_chart_annotation_dependencies,
    import_charts,
)
from superset.commands.dashboard.exceptions import DashboardImportError
from superset.commands.dashboard.importers.v1.utils import (
    find_chart_uuids,
    find_native_filter_datasets,
    fit_imported_dashboard_defaults,
    import_dashboard,
    update_id_refs,
)
from superset.commands.database.importers.v1.utils import import_database
from superset.commands.dataset.exceptions import MultiCatalogDisabledValidationError
from superset.commands.dataset.importers.v1.utils import import_dataset
from superset.commands.exceptions import CommandInvalidError
from superset.commands.importers.v1 import import_validation_error, ImportModelsCommand
from superset.commands.importers.v1.errors import (
    import_error_context,
    ImportBundleError,
)
from superset.commands.importers.v1.utils import (
    find_existing_for_import,
    import_tag,
)
from superset.commands.theme.import_themes import import_theme
from superset.commands.utils import update_chart_config_dataset
from superset.daos.dashboard import DashboardDAO
from superset.dashboards.schemas import ImportV1DashboardSchema
from superset.databases.schemas import ImportV1DatabaseSchema
from superset.datasets.schemas import ImportV1DatasetSchema
from superset.extensions import feature_flag_manager
from superset.migrations.shared.native_filters import migrate_dashboard
from superset.models.dashboard import Dashboard, dashboard_slices
from superset.models.slice import Slice
from superset.semantic_layers.import_export import (
    consume_chart_semantic_reference,
    resolve_bundle_references,
    restore_dashboard_references,
)
from superset.subjects.utils import get_default_viewers_for_current_user
from superset.themes.schemas import ImportV1ThemeSchema
from superset.time_range_limits.adjustments import (
    check_consent,
    TimeRangeAdjustment,
)
from superset.utils.decorators import transaction

logger = logging.getLogger(__name__)


class ImportDashboardsCommand(ImportModelsCommand):
    """Import dashboards"""

    dao = DashboardDAO
    model_name = "dashboard"
    prefix = "dashboards/"
    schemas: dict[str, Schema] = {
        "annotation_layers/": ImportV1AnnotationLayerSchema(),
        "charts/": ImportV1ChartSchema(),
        "dashboards/": ImportV1DashboardSchema(),
        "datasets/": ImportV1DatasetSchema(),
        # Related databases are reused rather than overwritten, unless
        # `overwrite_all` is set (see `__init__`).
        "databases/": ImportV1DatabaseSchema(overwrites_existing=False),
        "themes/": ImportV1ThemeSchema(),
    }
    import_error = DashboardImportError

    def __init__(self, contents: dict[str, str], *args: Any, **kwargs: Any) -> None:
        self.overwrite_all = kwargs.pop("overwrite_all", False)
        self.adjust_time_ranges = kwargs.pop("adjust_time_ranges", False)
        self.time_range_adjustments_fingerprint = kwargs.pop(
            "time_range_adjustments_fingerprint", None
        )
        super().__init__(contents, *args, **kwargs)
        # With both flags set, `_import` overwrites related databases, so their
        # schema must ask for any secret the stored connection cannot reveal.
        self.schemas = {
            **self.schemas,
            "databases/": ImportV1DatabaseSchema(
                overwrites_existing=self.overwrite and self.overwrite_all
            ),
        }

    def _dataset_overwrite(self) -> bool:
        """Whether this command writes existing bundled datasets."""
        return self.overwrite and self.overwrite_all

    def _prevent_overwrite_existing_model(  # pylint: disable=invalid-name
        self, exceptions: list[ValidationError]
    ) -> None:
        """Dashboards are also identified by ``slug`` on import.

        ``import_dashboard()`` resolves a config carrying a fresh UUID but a
        slug owned by an existing *active* dashboard onto that row, so the
        overwrite gate must treat that collision like a UUID match: without
        ``overwrite`` the import would silently merge the bundle's charts
        into the slug-owning dashboard, and with ``overwrite`` it would
        replace a dashboard the user never saw in the confirmation prompt
        (which lists files, not UUIDs). The message matches the UUID branch
        verbatim so the ImportModal's ``already exists`` detection keeps
        working; soft-deleted owners are left to the restore path.

        A config whose UUID already matches a row (live or soft-deleted) is
        skipped: a live match is flagged by the base UUID check, and a
        soft-deleted match takes the restore path in ``import_dashboard()``,
        which runs its own slug-twin check and raises a specific error.
        Flagging it here would only send the user through an OVERWRITE prompt
        that dead-ends on that restore error.
        """
        super()._prevent_overwrite_existing_model(exceptions)
        if self.overwrite:
            return
        for file_name, config in self._configs.items():
            slug = config.get("slug")
            # ``slug is None`` rather than ``not slug``: ``import_dashboard()``
            # resolves a slug collision with ``is not None``, so an empty-string
            # slug is an identity value there and must be gated here too.
            if slug is None or not file_name.startswith(self.prefix):
                continue
            if find_existing_for_import(Dashboard, config["uuid"]) is not None:
                continue
            owner = (
                db.session.query(Dashboard)
                .filter(
                    Dashboard.slug == slug,
                    Dashboard.deleted_at.is_(None),
                )
                .one_or_none()
            )
            if owner is not None and str(owner.uuid) != config["uuid"]:
                exceptions.append(
                    ValidationError(
                        {
                            file_name: (
                                f"{self.model_name.title()} already exists "
                                "and `overwrite=true` was not passed"
                            ),
                        }
                    )
                )

    # not sure if overriding run is the best approach here
    # it works fine and is better than a global variable imo
    # open to suggestions
    @transaction()
    def run(self) -> None:
        self.validate()

        with import_error_context("dashboard bundle"):
            self._import(
                self._configs,
                self.overwrite,
                self.contents,
                overwrite_all=self.overwrite_all,
                adjust_time_ranges=self.adjust_time_ranges,
                time_range_adjustments_fingerprint=(
                    self.time_range_adjustments_fingerprint
                ),
            )

    # TODO (betodealmeida): refactor to use code from other commands
    # pylint: disable=too-many-branches, too-many-locals, too-many-statements
    @staticmethod
    # ruff: noqa: C901
    def _import(
        configs: dict[str, Any],
        overwrite: bool = False,
        contents: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> None:
        contents = {} if contents is None else contents
        semantic_info: dict[str, dict[str, Any]] = resolve_bundle_references(configs)
        # discover charts, datasets, and themes associated with dashboards
        chart_uuids: set[str] = set()
        dataset_uuids: set[str] = set()
        theme_uuids: set[str] = set()
        for file_name, config in configs.items():
            if file_name.startswith("dashboards/"):
                chart_uuids.update(find_chart_uuids(config["position"]))
                dataset_uuids.update(
                    find_native_filter_datasets(config.get("metadata", {}))
                )
                # discover theme associated with dashboard
                if config.get("theme_uuid"):
                    theme_uuids.add(config["theme_uuid"])

        # discover charts used as annotation sources by those charts, which can
        # be in the bundle without being in any dashboard layout
        chart_configs_by_uuid: dict[str, dict[str, Any]] = {
            str(config["uuid"]): config
            for file_name, config in configs.items()
            if file_name.startswith("charts/")
        }
        pending_chart_uuids: list[str] = list(chart_uuids)
        while pending_chart_uuids:
            chart_config = chart_configs_by_uuid.get(pending_chart_uuids.pop())
            if chart_config is None:
                continue
            for dependency_uuid in get_chart_annotation_dependencies(chart_config):
                if dependency_uuid not in chart_uuids:
                    chart_uuids.add(dependency_uuid)
                    pending_chart_uuids.append(dependency_uuid)

        # discover datasets associated with charts
        for file_name, config in configs.items():
            if (
                file_name.startswith("charts/")
                and config["uuid"] in chart_uuids
                and "dataset_uuid" in config
            ):
                dataset_uuids.add(config["dataset_uuid"])

        # discover databases associated with datasets
        database_uuids: set[str] = set()
        for file_name, config in configs.items():
            if file_name.startswith("datasets/") and config["uuid"] in dataset_uuids:
                database_uuids.add(config["database_uuid"])

        # Layout and native-filter UUIDs can outlive their exported assets.
        # Only require dependencies of files that will actually be imported.
        required_datasets = {
            config["dataset_uuid"]
            for name, config in configs.items()
            if name.startswith("charts/")
            and config["uuid"] in chart_uuids
            and "dataset_uuid" in config
        }
        for prefix, required, asset_type in (
            ("datasets/", required_datasets, _("dataset")),
            ("databases/", database_uuids, _("database")),
        ):
            supplied = {
                str(config["uuid"])
                for name, config in configs.items()
                if name.startswith(prefix)
            }
            if required - supplied:
                raise ImportBundleError(
                    _(
                        "The bundle is missing a %(asset_type)s required by an "
                        "imported "
                        "asset. Re-export the dashboard with its dependencies from a "
                        "compatible Superset version, then retry.",
                        asset_type=asset_type,
                    )
                )

        # assets inside dashboard databases, datasets and charts
        # should be overwritten only if both flags are set to True
        overwrite_assets = overwrite and kwargs.get("overwrite_all", False)

        # import related themes
        theme_ids: dict[str, int] = {}
        for file_name, config in configs.items():
            if file_name.startswith("themes/") and config["uuid"] in theme_uuids:
                theme = import_theme(config, overwrite=False)
                if theme:
                    theme_ids[str(theme.uuid)] = theme.id

        # import related databases
        database_ids: dict[str, int] = {}
        database_configs: dict[str, dict[str, Any]] = {}
        for file_name, config in configs.items():
            if file_name.startswith("databases/") and config["uuid"] in database_uuids:
                # Keep engine metadata after import_database consumes the config.
                database_config = config.copy()
                # Dashboard bundles carry only some Secure Extra blocks.
                with import_error_context(
                    file_name, database_config, use_existing=not overwrite_assets
                ):
                    database = import_database(
                        config, overwrite=overwrite_assets, partial_secure_extra=True
                    )
                database_ids[str(database.uuid)] = database.id
                database_configs[str(database.uuid)] = database_config

        # import datasets with the correct parent ref
        dataset_info: dict[str, dict[str, Any]] = {}
        for file_name, config in configs.items():
            if (
                file_name.startswith("datasets/")
                and config["database_uuid"] in database_ids
            ):
                config["database_id"] = database_ids[config["database_uuid"]]
                with import_error_context(
                    file_name, database_configs[config["database_uuid"]]
                ):
                    try:
                        dataset = import_dataset(config, overwrite=overwrite_assets)
                    except MultiCatalogDisabledValidationError as ex:
                        # surface as a 422 validation error before
                        # import_error_context's generic handler wraps it
                        # into a logged ImportAssetError, matching
                        # ImportDatasetsCommand._import's handling of the
                        # same error for dataset-only imports
                        raise CommandInvalidError(
                            "; ".join(str(message) for message in ex.messages),
                            [ex],
                        ) from ex
                # Key on the bundle's own uuid, which is what the bundle's
                # charts reference. An import that resolves onto an existing
                # dataset by physical identity returns a row whose uuid
                # differs, and keying on that would strand those charts.
                dataset_info[str(config["uuid"])] = {
                    "datasource_id": dataset.id,
                    "datasource_type": dataset.datasource_type,
                    "datasource_name": dataset.table_name,
                }

        # import annotation layers before charts so UUID→ID maps are ready
        annotation_layer_ids: dict[str, int] = {}
        for file_name, config in configs.items():
            if file_name.startswith("annotation_layers/"):
                layer = import_annotation_layer(config, overwrite=overwrite_assets)
                annotation_layer_ids[str(layer.uuid)] = layer.id

        # Resolve the creator's default viewers once for the whole bundle
        # rather than once per chart/dashboard (a membership query each).
        default_viewers = get_default_viewers_for_current_user()

        # import charts with the correct parent ref
        charts = []
        chart_ids: dict[str, int] = {}
        chart_configs: list[dict[str, Any]] = []
        for file_name, config in configs.items():
            if file_name.startswith("charts/") and (
                "datasource_ref" in config or config.get("dataset_uuid") in dataset_info
            ):
                # update datasource id, type, and name
                dataset_dict: dict[str, Any] | None = consume_chart_semantic_reference(
                    config, semantic_info
                )
                if dataset_dict is None:
                    dataset_dict = dataset_info[config["dataset_uuid"]]
                config = update_chart_config_dataset(config, dataset_dict)
                chart_configs.append(config)

        # annotation source charts are imported before the charts using them
        for config, chart in import_charts(
            chart_configs,
            overwrite=overwrite_assets,
            default_viewers=default_viewers,
            annotation_layer_ids=annotation_layer_ids,
            chart_ids=chart_ids,
        ):
            charts.append(chart)

            # Handle tags using import_tag function
            if feature_flag_manager.is_feature_enabled("TAGGING_SYSTEM"):
                if "tags" in config:
                    import_tag(config["tags"], contents, chart.id, "chart", db.session)

        # store the existing relationship between dashboards and charts
        # (only used when overwrite=False to avoid inserting duplicates)
        existing_relationships: set[tuple[int, int]] = set()
        if not overwrite:
            existing_relationships = set(
                db.session.execute(
                    select(dashboard_slices.c.dashboard_id, dashboard_slices.c.slice_id)
                ).fetchall()
            )

        # import dashboards
        #
        # Dashboard → charts associations go through the ORM relationship
        # (``dashboard.slices = [...]``) rather than Core
        # ``delete()``/``insert()`` on the ``dashboard_slices`` table.
        # Bulk DML via Core would emit a malformed INSERT into
        # ``dashboard_slices_version`` (missing the composite-PK columns)
        # because SQLAlchemy-Continuum's M2M tracker can't see per-row
        # column values when the DELETE/INSERT goes through the Core
        # layer. The same pattern is applied in
        # ``superset/commands/importers/v1/assets.py`` and the spike's
        # ``DatasetDAO.update_columns`` rewrite.
        dashboards: list[tuple[Dashboard, str, bool]] = []
        adjustments: list[TimeRangeAdjustment] = []
        for file_name, config in configs.items():
            if file_name.startswith("dashboards/"):
                restore_dashboard_references(
                    config.get("metadata") or {}, semantic_info
                )
                config = update_id_refs(config, chart_ids, dataset_info)
                # Handle theme UUID to ID mapping
                if "theme_uuid" in config and config["theme_uuid"] in theme_ids:
                    config["theme_id"] = theme_ids[config["theme_uuid"]]
                    del config["theme_uuid"]
                elif "theme_uuid" in config:
                    # Theme not found, set to None for graceful fallback
                    config["theme_id"] = None
                    del config["theme_uuid"]
                with import_error_context(file_name):
                    try:
                        dashboard, limit_changes = import_dashboard(
                            config, overwrite=overwrite, default_viewers=default_viewers
                        )
                    except CommandInvalidError as ex:
                        raise import_validation_error(
                            "dashboard",
                            [ValidationError({file_name: ex.normalized_messages()})],
                        ) from ex
                dashboards.append((dashboard, file_name, bool(limit_changes)))
                adjustments.extend(
                    replace(item, file_name=file_name) for item in limit_changes
                )

                # Resolve the dashboard's chart membership from the imported
                # position_json and apply it to the ORM relationship.
                target_chart_ids: list[int] = []
                for uuid in find_chart_uuids(config["position"]):
                    if uuid not in chart_ids:
                        continue
                    chart_id = chart_ids[uuid]
                    if (
                        overwrite
                        or (dashboard.id, chart_id) not in existing_relationships
                    ):
                        target_chart_ids.append(chart_id)

                if overwrite:
                    # Replace the dashboard's chart membership entirely.
                    dashboard.slices = (
                        db.session.query(Slice)
                        .filter(Slice.id.in_(target_chart_ids))
                        .all()
                        if target_chart_ids
                        else []
                    )
                    # Flush eagerly so the M2M rows land in
                    # ``dashboard_slices`` before any subsequent
                    # autoflush fires an inner-flush event handler
                    # that would reset the relationship change.
                    db.session.flush()
                elif target_chart_ids:
                    # Append only the new associations to existing ones.
                    new_slices = (
                        db.session.query(Slice)
                        .filter(Slice.id.in_(target_chart_ids))
                        .all()
                    )
                    dashboard.slices = list(dashboard.slices) + new_slices
                    db.session.flush()

                # Handle tags using import_tag function
                if feature_flag_manager.is_feature_enabled("TAGGING_SYSTEM"):
                    if "tags" in config:
                        target_tag_names = config["tags"]
                        import_tag(
                            target_tag_names,
                            contents,
                            dashboard.id,
                            "dashboard",
                            db.session,
                        )

        # Migrate any filter-box charts to native dashboard filters.
        for dashboard, file_name, clamped in dashboards:
            migrated: dict[str, str] = {}
            migrate_dashboard(dashboard, migrated)
            if clamped:
                with import_error_context(file_name):
                    try:
                        changes = fit_imported_dashboard_defaults(dashboard, migrated)
                    except CommandInvalidError as ex:
                        raise import_validation_error(
                            "dashboard",
                            [ValidationError({file_name: ex.normalized_messages()})],
                        ) from ex
                adjustments.extend(
                    replace(item, file_name=file_name) for item in changes
                )

        check_consent(
            adjustments,
            kwargs.get("adjust_time_ranges", False),
            kwargs.get("time_range_adjustments_fingerprint"),
        )

        # Remove all obsolete filter-box charts.
        for chart in charts:
            if chart.viz_type == "filter_box":
                db.session.delete(chart)
