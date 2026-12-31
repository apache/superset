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
from dataclasses import replace
from typing import Any, Optional

from marshmallow import Schema
from marshmallow.exceptions import ValidationError

from superset import db, security_manager
from superset.annotation_layers.schemas import ImportV1AnnotationLayerSchema
from superset.canvas.schemas import ImportV1CanvasSchema
from superset.charts.schemas import ImportV1ChartSchema
from superset.commands.annotation_layer.importers.v1.utils import (
    import_annotation_layer,
)
from superset.commands.base import BaseCommand
from superset.commands.canvas.apply_ops import publish_canvas_changed
from superset.commands.canvas.importers.v1.utils import import_canvas, import_widget
from superset.commands.chart.importers.v1.utils import import_charts
from superset.commands.dashboard.importers.v1.utils import (
    find_chart_uuids,
    fit_imported_dashboard_defaults,
    import_dashboard,
    update_id_refs,
)
from superset.commands.database.importers.v1.utils import import_database
from superset.commands.dataset.importers.v1.utils import import_dataset
from superset.commands.exceptions import (
    CommandInvalidError,
    ForbiddenError,
    ImportFailedError,
)
from superset.commands.importers.exceptions import IncorrectVersionError
from superset.commands.importers.v1.data_loads import deferred_data_loads
from superset.commands.importers.v1.utils import (
    get_resource_mappings_batched,
    import_tag,
    load_configs,
    load_metadata,
    summarize_validation_errors,
    validate_metadata_type,
)
from superset.commands.query.importers.v1.utils import import_saved_query
from superset.commands.theme.import_themes import import_theme
from superset.commands.utils import update_chart_config_dataset
from superset.connectors.sqla.models import SqlaTable
from superset.dashboards.schemas import ImportV1DashboardSchema
from superset.databases.schemas import ImportV1DatabaseSchema
from superset.datasets.schemas import ImportV1DatasetSchema
from superset.extensions import feature_flag_manager
from superset.migrations.shared.native_filters import migrate_dashboard
from superset.models.canvas import Canvas
from superset.models.core import Database, Theme
from superset.models.dashboard import Dashboard
from superset.models.slice import Slice
from superset.models.sql_lab import SavedQuery
from superset.queries.saved_queries.schemas import ImportV1SavedQuerySchema
from superset.semantic_layers.import_export import (
    consume_chart_semantic_reference,
    resolve_bundle_references,
    restore_dashboard_references,
    SemanticReferenceError,
)
from superset.subjects.utils import get_default_viewers_for_current_user
from superset.themes.schemas import ImportV1ThemeSchema
from superset.time_range_limits.adjustments import (
    check_consent,
    TimeRangeAdjustment,
    TimeRangeAdjustmentsRequiredError,
    TimeRangeDefaultsInvalidError,
)
from superset.utils.core import get_user
from superset.utils.decorators import on_error, transaction
from superset.widgets.models import Widget
from superset.widgets.schemas import ImportV1WidgetSchema


def _on_import_error(ex: Exception) -> None:
    """
    Keep dependency validation and deliberate import refusals actionable after
    the transaction rolls back.

    An ``ImportFailedError`` names what the bundle must change, e.g. a secret it
    must provide; re-raising it bare would leave only "unknown reason". The same
    holds for the errors ``validate`` raises for a bundle the client can fix:
    the ``CommandInvalidError`` carrying the per-file validation messages, and
    ``IncorrectVersionError`` for a missing or unsupported metadata file. Both
    are 422 client errors, so they must reach the caller unchanged instead of
    being reported as a server-side failure.
    """
    if isinstance(
        ex,
        (
            SemanticReferenceError,
            ImportFailedError,
            ForbiddenError,
            CommandInvalidError,
            IncorrectVersionError,
            TimeRangeAdjustmentsRequiredError,
            TimeRangeDefaultsInvalidError,
        ),
    ):
        raise ex
    on_error(ex, catches=(Exception,), reraise=ImportFailedError)


def _can_write_dashboard(dashboard: Dashboard) -> bool:
    """Return whether the current caller may modify ``dashboard``.

    Mirrors the per-object write check that ``import_dashboard`` applies before
    updating a dashboard: the caller needs the ``can_write`` grant on Dashboard
    and, for an already-persisted dashboard, must be able to access it and be an
    editor (or admin). Background / example-loader paths with no request user
    established trust at the command level and are allowed, matching
    ``import_dashboard``'s own ``user is None`` short-circuit, and newly created
    dashboards pass because the caller is registered as their editor.
    """
    if not security_manager.can_access("can_write", "Dashboard"):
        return False
    if get_user() is None:
        return True
    return security_manager.can_access_dashboard(dashboard) and (
        security_manager.is_editor(dashboard) or security_manager.is_admin()
    )


class ImportAssetsCommand(BaseCommand):
    """
    Command for importing databases, datasets, charts, dashboards, saved
    queries and canvases.

    This command is used for managing Superset assets externally under source control,
    and will overwrite everything.
    """

    schemas: dict[str, Schema] = {
        "annotation_layers/": ImportV1AnnotationLayerSchema(),
        "charts/": ImportV1ChartSchema(),
        "dashboards/": ImportV1DashboardSchema(),
        "datasets/": ImportV1DatasetSchema(),
        "databases/": ImportV1DatabaseSchema(),
        "queries/": ImportV1SavedQuerySchema(),
        "canvases/": ImportV1CanvasSchema(),
        "themes/": ImportV1ThemeSchema(),
        "widgets/": ImportV1WidgetSchema(),
    }

    # pylint: disable=unused-argument
    def __init__(self, contents: dict[str, str], *args: Any, **kwargs: Any):
        self.contents = contents
        self.passwords: dict[str, str] = kwargs.get("passwords") or {}
        self.ssh_tunnel_passwords: dict[str, str] = (
            kwargs.get("ssh_tunnel_passwords") or {}
        )
        self.ssh_tunnel_private_keys: dict[str, str] = (
            kwargs.get("ssh_tunnel_private_keys") or {}
        )
        self.ssh_tunnel_priv_key_passwords: dict[str, str] = (
            kwargs.get("ssh_tunnel_priv_key_passwords") or {}
        )
        self.encrypted_extra_secrets: dict[str, dict[str, str]] = (
            kwargs.get("encrypted_extra_secrets") or {}
        )
        self.sparse = kwargs.get("sparse", False)
        self.ignore_unknown_fields: bool = kwargs.get("ignore_unknown_fields", False)
        self.warnings: list[str] = []
        # Overwritten canvases, notified once the import has committed.
        self.changed_canvas_ids: list[int] = []
        # Defaults to ``True`` for backwards compatibility: historically this
        # command always overwrote existing assets.
        self.overwrite: bool = kwargs.get("overwrite", True)
        self.adjust_time_ranges: bool = kwargs.get("adjust_time_ranges", False)
        self.time_range_adjustments_fingerprint: Optional[str] = kwargs.get(
            "time_range_adjustments_fingerprint"
        )

    # pylint: disable=too-many-locals
    @staticmethod
    def _import(  # noqa: C901
        configs: dict[str, Any],
        sparse: bool = False,
        contents: Optional[dict[str, Any]] = None,
        overwrite: bool = True,
        adjust_time_ranges: bool = False,
        fingerprint: Optional[str] = None,
        warnings: Optional[list[str]] = None,
        changed_canvas_ids: Optional[list[int]] = None,
    ) -> None:
        contents = {} if contents is None else contents
        semantic_info: dict[str, dict[str, Any]] = resolve_bundle_references(configs)
        # import databases first
        database_ids: dict[str, int] = {}
        dataset_info: dict[str, dict[str, Any]] = {}
        chart_ids: dict[str, int] = {}
        if sparse:
            chart_ids = get_resource_mappings_batched(Slice)
            database_ids = get_resource_mappings_batched(Database)
            dataset_info = get_resource_mappings_batched(
                SqlaTable,
                value_func=lambda x: {
                    "datasource_id": x.id,
                    "datasource_type": x.datasource_type,
                    "datasource_name": x.datasource_name,
                },
            )

        for file_name, config in configs.items():
            if file_name.startswith("databases/"):
                database = import_database(config, overwrite=overwrite)
                database_ids[str(database.uuid)] = database.id

        # import saved queries
        for file_name, config in configs.items():
            if file_name.startswith("queries/"):
                config["db_id"] = database_ids[config["database_uuid"]]
                import_saved_query(config, overwrite=overwrite)

        # import datasets
        for file_name, config in configs.items():
            if file_name.startswith("datasets/"):
                config["database_id"] = database_ids[config["database_uuid"]]
                dataset = import_dataset(config, overwrite=overwrite)
                # Key on the bundle's own uuid, which is what the bundle's
                # charts reference. An import that resolves onto an existing
                # dataset by physical identity returns a row whose uuid
                # differs, and keying on that would strand those charts.
                dataset_info[str(config["uuid"])] = {
                    "datasource_id": dataset.id,
                    "datasource_type": dataset.datasource_type,
                    "datasource_name": dataset.table_name,
                }

        # Resolve the creator's default viewers once for the whole bundle
        # rather than once per chart/dashboard (a membership query each).
        default_viewers = get_default_viewers_for_current_user()

        # import annotation layers before charts so UUID→ID maps are ready
        annotation_layer_ids: dict[str, int] = {}
        for file_name, config in configs.items():
            if file_name.startswith("annotation_layers/"):
                layer = import_annotation_layer(config, overwrite=overwrite)
                annotation_layer_ids[str(layer.uuid)] = layer.id

        # import charts; annotation source charts go before the charts using them
        chart_configs: list[dict[str, Any]] = []
        for file_name, config in configs.items():
            if file_name.startswith("charts/"):
                dataset_dict: dict[str, Any] | None = consume_chart_semantic_reference(
                    config, semantic_info
                )
                if dataset_dict is None:
                    dataset_dict = dataset_info[config["dataset_uuid"]]
                chart_configs.append(update_chart_config_dataset(config, dataset_dict))
        charts = []
        for config, chart in import_charts(
            chart_configs,
            overwrite=overwrite,
            default_viewers=default_viewers,
            annotation_layer_ids=annotation_layer_ids,
            chart_ids=chart_ids,
        ):
            charts.append(chart)

            # Handle tags using import_tag function
            if feature_flag_manager.is_feature_enabled("TAGGING_SYSTEM"):
                if "tags" in config:
                    import_tag(config["tags"], contents, chart.id, "chart", db.session)

        # Import themes before dashboards (and canvases), whenever the
        # bundle carries them: a dashboard's theme travels by UUID and
        # can only be mapped to a local id once the theme exists here.
        theme_ids: dict[str, int] = {}
        for file_name, config in configs.items():
            if file_name.startswith("themes/"):
                theme = import_theme(config, overwrite=overwrite)
                if theme:
                    theme_ids[str(theme.uuid)] = theme.id

        # import dashboards
        adjustments: list[TimeRangeAdjustment] = []
        for file_name, config in configs.items():
            if file_name.startswith("dashboards/"):
                restore_dashboard_references(
                    config.get("metadata") or {}, semantic_info
                )
                config = update_id_refs(config, chart_ids, dataset_info)
                # Map the dashboard's theme UUID to a local id, as the
                # dashboard importer does; a theme already here (sparse
                # import) resolves too, and one that resolves nowhere
                # falls back to no theme.
                if "theme_uuid" in config:
                    theme_uuid = config.pop("theme_uuid")
                    theme_id = theme_ids.get(str(theme_uuid)) if theme_uuid else None
                    if theme_id is None and theme_uuid:
                        existing_theme = (
                            db.session.query(Theme)
                            .filter_by(uuid=str(theme_uuid))
                            .one_or_none()
                        )
                        theme_id = existing_theme.id if existing_theme else None
                    config["theme_id"] = theme_id
                try:
                    dashboard, changes = import_dashboard(
                        config, overwrite=overwrite, default_viewers=default_viewers
                    )
                except CommandInvalidError as ex:
                    raise ImportFailedError(
                        f"{file_name}: {ex.normalized_messages()}"
                    ) from ex

                # set ref in the dashboard_slices table
                #
                # Only reassign the chart associations when the caller is
                # permitted to write this dashboard. ``import_dashboard`` applies
                # a per-object write check and returns an *existing* dashboard
                # unchanged when the caller lacks that permission (no
                # ``can_write`` grant, or not an editor/admin of the dashboard);
                # rewriting ``dashboard.slices`` here regardless would modify an
                # existing dashboard's charts from the bundle position without
                # going through the same check. Newly created dashboards (the
                # caller is their editor) and dashboards the caller may edit are
                # unaffected.
                if _can_write_dashboard(dashboard):
                    # Use ORM-level reassignment instead of Core
                    # delete()/insert() so SQLAlchemy-Continuum's M2M tracker
                    # sees per-row changes through the ORM. Bulk DML via Core
                    # would emit a malformed INSERT into
                    # ``dashboard_slices_version`` (missing the composite-PK
                    # columns) — see the parallel rewrite in
                    # ``DatasetDAO.update_columns`` and the test-factory's
                    # ``delete_dashboard_slices_associations`` for the same
                    # reason.
                    slice_ids: list[int] = []
                    for uuid in find_chart_uuids(config["position"]):
                        # Skip charts that weren't part of this import;
                        # ``continue`` (not ``break``) so a single
                        # missing/unresolved chart uuid doesn't truncate the
                        # rest. ``find_chart_uuids`` returns a set, so a
                        # ``break`` here would drop a non-deterministic subset of
                        # the dashboard's charts.
                        if uuid not in chart_ids:
                            continue
                        slice_ids.append(chart_ids[uuid])

                    dashboard.slices = (
                        db.session.query(Slice).filter(Slice.id.in_(slice_ids)).all()
                        if slice_ids
                        else []
                    )
                    # Flush eagerly so the M2M rows land in
                    # ``dashboard_slices`` before any subsequent autoflush
                    # fires an inner-flush event handler that would reset
                    # the relationship change (cf. the SAWarning at
                    # ``superset/models/helpers.py`` re. "attribute history
                    # events accumulated ... have been reset").
                    db.session.flush()

                # Handle tags using import_tag function
                if feature_flag_manager.is_feature_enabled("TAGGING_SYSTEM"):
                    if "tags" in config:
                        import_tag(
                            config["tags"],
                            contents,
                            dashboard.id,
                            "dashboard",
                            db.session,
                        )

                # Migrate any filter-box charts to native dashboard filters.
                migrated: dict[str, str] = {}
                migrate_dashboard(dashboard, migrated)
                if changes:
                    try:
                        changes += fit_imported_dashboard_defaults(dashboard, migrated)
                    except TimeRangeDefaultsInvalidError as ex:
                        raise TimeRangeDefaultsInvalidError(
                            f"Error importing dashboard: {file_name}: "
                            f"{ex.normalized_messages()}",
                            [ValidationError({file_name: ex.normalized_messages()})],
                        ) from ex
                adjustments.extend(
                    replace(item, file_name=file_name) for item in changes
                )

        check_consent(adjustments, adjust_time_ranges, fingerprint)

        # Import canvases last: they place saved widgets and reference the
        # charts, datasets and themes above by UUID. Canvases exist only
        # behind the CANVAS flag, so a bundle carrying them is refused
        # where the flag is off rather than landing invisible canvases.
        canvas_configs = {
            file_name: config
            for file_name, config in configs.items()
            if file_name.startswith(("canvases/", "widgets/"))
        }
        if canvas_configs:
            if not feature_flag_manager.is_feature_enabled("CANVAS"):
                raise ImportFailedError(
                    "This bundle contains canvases, but the CANVAS feature "
                    "flag is not enabled on this instance; enable it and "
                    "retry the import"
                )
            for file_name, config in canvas_configs.items():
                if file_name.startswith("widgets/"):
                    import_widget(config, overwrite=overwrite, warnings=warnings)
            for file_name, config in canvas_configs.items():
                if file_name.startswith("canvases/"):
                    import_canvas(
                        config,
                        overwrite=overwrite,
                        warnings=warnings,
                        changed_canvas_ids=changed_canvas_ids,
                    )

        # Remove all obsolete filter-box charts.
        for chart in charts:
            if chart.viz_type == "filter_box":
                db.session.delete(chart)

    def run(self) -> None:
        self.changed_canvas_ids.clear()
        self._run_import()
        # Only once the import transaction has committed may open pages
        # be told an overwritten canvas changed, as after a draft commit
        # or a version restore; a failure rolls everything back and
        # publishes nothing.
        for canvas_id in self.changed_canvas_ids:
            publish_canvas_changed(canvas_id)

    @transaction(on_error=_on_import_error)
    def _run_import(self) -> None:
        configs, warnings = self._configs_from_validate()
        # Callers read ``command.warnings`` after ``run()``.
        self.warnings = warnings
        with deferred_data_loads():
            self._import(
                configs,
                self.sparse,
                self.contents,
                self.overwrite,
                self.adjust_time_ranges,
                self.time_range_adjustments_fingerprint,
                warnings=self.warnings,
                changed_canvas_ids=self.changed_canvas_ids,
            )

    # Maps asset file prefixes to the model class used to look up UUIDs for
    # the "already exists" validation check when ``overwrite`` is ``False``.
    _MODEL_BY_PREFIX: dict[str, Any] = {
        "databases/": Database,
        "datasets/": SqlaTable,
        "charts/": Slice,
        "dashboards/": Dashboard,
        "queries/": SavedQuery,
        "canvases/": Canvas,
        "widgets/": Widget,
    }

    def _bundle_entries_by_prefix(
        self, configs: dict[str, Any]
    ) -> dict[str, list[tuple[str, str]]]:
        """Group ``(file_name, uuid)`` pairs from the bundle by asset prefix."""
        bundle_by_prefix: dict[str, list[tuple[str, str]]] = {
            prefix: [] for prefix in self._MODEL_BY_PREFIX
        }
        for file_name, config in configs.items():
            uuid = config.get("uuid")
            if not uuid:
                continue
            for prefix in bundle_by_prefix:
                if file_name.startswith(prefix):
                    bundle_by_prefix[prefix].append((file_name, str(uuid)))
                    break
        return bundle_by_prefix

    def _prevent_overwrite_existing_assets(
        self, exceptions: list[ValidationError], configs: dict[str, Any]
    ) -> None:
        """
        When ``overwrite`` is ``False``, raise a clear validation error for any
        asset in the bundle whose UUID already exists in the database.

        Only the UUIDs present in the import bundle are queried (per prefix),
        so the cost scales with the bundle size rather than with the total
        number of stored assets.
        """
        if self.overwrite:
            return

        for prefix, entries in self._bundle_entries_by_prefix(configs).items():
            if not entries:
                continue
            model_cls = self._MODEL_BY_PREFIX[prefix]
            incoming_uuids = [uuid for _, uuid in entries]
            existing_uuids = {
                str(uuid)
                for (uuid,) in db.session.query(model_cls.uuid)
                .filter(model_cls.uuid.in_(incoming_uuids))
                .all()
            }
            if not existing_uuids:
                continue
            model_name = model_cls.__name__
            for file_name, uuid in entries:
                if uuid in existing_uuids:
                    exceptions.append(
                        ValidationError(
                            {
                                file_name: (
                                    f"{model_name} already exists "
                                    "and `overwrite=true` was not passed"
                                ),
                            }
                        )
                    )

    # Cross-references between bundle assets, as ``(referencing prefix,
    # reference field, referenced prefix, referenced model, referenced
    # asset name)``. ``_import`` resolves each reference against the
    # referenced assets included in the bundle -- plus, for sparse
    # imports, the ones already in the database -- so a reference that
    # resolves nowhere raises an unhandled ``KeyError`` partway through
    # the import.
    _REFERENCES: list[tuple[str, str, str, Any, str]] = [
        ("charts/", "dataset_uuid", "datasets/", SqlaTable, "Dataset"),
        ("datasets/", "database_uuid", "databases/", Database, "Database"),
        ("queries/", "database_uuid", "databases/", Database, "Database"),
    ]

    def _validate_bundle_references(
        self, exceptions: list[ValidationError], configs: dict[str, Any]
    ) -> None:
        """
        Collect a validation error for every bundle cross-reference that
        ``_import`` cannot resolve (see ``_REFERENCES``), naming the file
        that carries the reference and the asset it points to.

        Only the referenced UUIDs that are missing from the bundle are
        looked up in the database, so the cost scales with the number of
        unresolved references rather than with the total number of stored
        assets.
        """
        bundle_uuids = {
            prefix: {uuid for _, uuid in entries}
            for prefix, entries in self._bundle_entries_by_prefix(configs).items()
        }
        for prefix, field, target_prefix, model, target_name in self._REFERENCES:
            unresolved: dict[str, list[str]] = {}
            for file_name, config in configs.items():
                if not file_name.startswith(prefix):
                    continue
                target = config.get(field)
                if not target:
                    continue
                target = str(target)
                if target not in bundle_uuids[target_prefix]:
                    unresolved.setdefault(target, []).append(file_name)
            if unresolved:
                self._flag_unresolved_references(
                    unresolved, model, target_name, exceptions
                )

    def _flag_unresolved_references(
        self,
        unresolved: dict[str, list[str]],
        model: Any,
        target_name: str,
        exceptions: list[ValidationError],
    ) -> None:
        """
        Append a validation error for each reference in ``unresolved``
        (referenced UUID -> files carrying the reference) that the
        database cannot resolve either. Sparse imports resolve references
        against the database, so only non-sparse imports flag a reference
        to an asset that exists there but is not in the bundle.
        """
        existing = {
            str(uuid)
            for (uuid,) in db.session.query(model.uuid)
            .filter(model.uuid.in_(list(unresolved)))
            .all()
        }
        for target, file_names in unresolved.items():
            if target in existing and self.sparse:
                continue
            if target in existing:
                message = (
                    f"{target_name} {target} exists in the database but "
                    "is not included in the bundle; include it in the "
                    "bundle or import with sparse=true"
                )
            else:
                message = (
                    f"{target_name} {target} is not included in the "
                    "bundle and does not exist in the database"
                )
            for file_name in file_names:
                exceptions.append(ValidationError({file_name: message}))

    def validate(  # type: ignore[override]
        self,
    ) -> tuple[dict[str, Any], list[str]]:
        return self._validated_configs()

    def _configs_from_validate(self) -> tuple[dict[str, Any], list[str]]:
        """Run ``validate()`` and return the configs and warnings it checked.

        ``validate()`` stays the extension point, so a subclass that only
        overrides it still has those checks run. The built-in ``validate()``
        returns the checked pair, and ``run()`` uses that pair.
        """
        validated = self.validate()
        if validated is None:
            return self._validated_configs()
        return validated

    def _validated_configs(self) -> tuple[dict[str, Any], list[str]]:
        """Parse and check the assets bundle without storing command state."""
        exceptions: list[ValidationError] = []
        warnings: list[str] = []

        # verify that the metadata file is present and valid
        try:
            metadata: Optional[dict[str, str]] = load_metadata(self.contents)
        except ValidationError as exc:
            exceptions.append(exc)
            metadata = None
        validate_metadata_type(metadata, "assets", exceptions)

        configs = load_configs(
            self.contents,
            self.schemas,
            self.passwords,
            exceptions,
            self.ssh_tunnel_passwords,
            self.ssh_tunnel_private_keys,
            self.ssh_tunnel_priv_key_passwords,
            self.encrypted_extra_secrets,
            ignore_unknown_fields=self.ignore_unknown_fields,
            warnings=warnings,
        )
        self._prevent_overwrite_existing_assets(exceptions, configs)
        self._validate_bundle_references(exceptions, configs)

        if exceptions:
            raise CommandInvalidError(
                summarize_validation_errors("assets", exceptions), exceptions
            )
        return configs, warnings
