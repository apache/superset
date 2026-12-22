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

import copy
import logging
from inspect import isclass
from typing import Any
from uuid import UUID

import yaml
from flask_babel import _

from superset import db, security_manager
from superset.commands.chart.query_context_builder import (
    bind_slice_id,
    build_query_context_config,
)
from superset.commands.exceptions import ForbiddenError, ImportRefusedError
from superset.commands.importers.v1.utils import (
    apply_extra_import_fields,
    find_existing_for_import,
)
from superset.dashboards.excel_export.multi_dataset import (
    chart_config_queries_two_datasets,
)
from superset.extensions import feature_flag_manager
from superset.migrations.shared.migrate_viz import processors
from superset.migrations.shared.migrate_viz.base import MigrateViz
from superset.models.annotations import AnnotationLayer
from superset.models.slice import Slice
from superset.subjects.models import Subject
from superset.utils import json
from superset.utils.core import (
    ANNOTATION_SOURCE_TYPES_WITH_CHART_REFERENCE,
    AnnotationType,
    get_annotation_layer_lists,
    get_user,
)
from superset.utils.dict_import_export import (
    SELECTED_CHARTS_FILE_NAME,
    SELECTED_CHARTS_KEY,
)

logger = logging.getLogger(__name__)


def filter_chart_annotations(
    chart_config: dict[str, Any],
    annotation_layer_ids: dict[str, int] | None = None,
    chart_ids: dict[str, int] | None = None,
    pending_chart_uuids: set[str] | None = None,
) -> None:
    """
    Resolve annotation references in ``params`` from exported UUIDs to local
    integer IDs. See ``_resolve_annotation_list`` for the rules.
    """
    params = chart_config.get("params", {})
    annotation_layers = params.get("annotation_layers", [])
    _resolve_annotation_list(
        annotation_layers,
        annotation_layer_ids,
        chart_ids,
        pending_chart_uuids,
        chart_uuid=chart_config.get("uuid"),
    )
    params["annotation_layers"] = annotation_layers


def _ensure_can_read_existing_chart(
    existing: Slice,
    user: Any,
    error_message: str,
) -> None:
    # Reusing an existing chart matched by UUID (returning it so the bundle
    # attaches it unchanged) requires the same read access the create / update
    # paths already enforce. Keyed on ``user``: background / example-loader
    # paths run without a request user and have established trust at the
    # command level, mirroring the editorship checks below.
    if user and not security_manager.can_access_chart(existing):
        raise ForbiddenError(error_message)


def _ensure_can_edit_existing_chart(
    existing: Slice,
    user: Any,
    error_message: str,
) -> None:
    if user and (
        not security_manager.can_access_chart(existing)
        or not security_manager.is_editor(existing)
    ):
        raise ForbiddenError(error_message)


def _restore_existing_chart_for_import(
    existing: Slice,
    config: dict[str, Any],
    can_write: bool,
    user: Any,
) -> None:
    # RESTORE path — re-importing a soft-deleted UUID is an implicit
    # restore-with-update, a distinct operation from overwriting an
    # alive row, so it is handled in its own branch.
    if not can_write:
        # Case B: don't silently return a soft-deleted row to a caller
        # without write permission — that would let the dashboard
        # importer reattach to a deleted chart and produce a broken
        # dashboard.
        # Name the chart: a dashboard bundle imports many charts, and
        # without the identity the operator can't tell which of N
        # charts in the bundle hit the soft-deleted match.
        raise ForbiddenError(
            f"Chart {existing.slice_name!r} (uuid {config['uuid']}) "
            f"was deleted and re-import requires can_write "
            f"permission to restore it"
        )
    # ``user`` is None on background / example-loader paths; combined
    # with ``can_write`` (typically from ``ignore_permissions=True``)
    # the editorship check is intentionally skipped because the caller
    # already established trust.
    _ensure_can_edit_existing_chart(
        existing,
        user,
        f"Chart {existing.slice_name!r} (uuid {config['uuid']}) "
        f"already exists and user doesn't have permissions to restore it",
    )
    # Restore in place (clear ``deleted_at``) rather than
    # hard-delete-and-replace: a hard delete would cascade to
    # dashboard_slices and other FK references, breaking the dashboards
    # that previously embedded this chart.
    #
    # How the restore lands as an UPDATE: clearing
    # ``existing.deleted_at`` marks the in-session row dirty and the
    # explicit flush emits the ``deleted_at = NULL`` UPDATE before
    # ``Slice.import_from_dict`` (below) does its own query-by-uuid
    # lookup. Without the flush we would rely on autoflush ahead of that
    # internal query — correct under default session config but a hidden
    # contract; the explicit flush makes it robust. The lookup then
    # finds the now-live row (the listener filters ``deleted_at IS
    # NULL``) and ``import_from_dict`` applies the config as field
    # updates on the existing object, preserving the PK.
    existing.restore()
    db.session.flush()
    config["id"] = existing.id


def _prepare_existing_chart_for_import(
    existing: Slice,
    config: dict[str, Any],
    overwrite: bool,
    can_write: bool,
    user: Any,
) -> Slice | None:
    if existing.deleted_at is not None:
        _restore_existing_chart_for_import(existing, config, can_write, user)
        return None

    # OVERWRITE path — existing alive row. Without ``overwrite`` or
    # write permission, return it unchanged (the pre-soft-delete
    # overwrite-without-permission behaviour). The caller still has to
    # be able to read the chart it is reusing, matching the read access
    # the create / update paths enforce.
    if not overwrite or not can_write:
        _ensure_can_read_existing_chart(
            existing,
            user,
            f"Chart {existing.slice_name!r} (uuid {config['uuid']}) "
            f"already exists and user doesn't have permission to read it",
        )
        return existing
    _ensure_can_edit_existing_chart(
        existing,
        user,
        "A chart already exists and user doesn't have permissions to overwrite it",
    )
    config["id"] = existing.id
    return None


def _synthesize_query_context_if_absent(config: dict[str, Any]) -> bool:
    """
    Synthesize a ``query_context`` for an imported chart that arrives without
    one, so the first ``GET /api/v1/chart/{pk}/data/`` returns data instead of
    HTTP 400 "Chart has no query context saved" (issue #33615). Guarded
    on an ABSENT context so an existing/remapped one is never overwritten;
    mutates ``config`` in place and returns whether it synthesized one.

    The context is derived from the chart's (migrated) ``params`` + the
    importer-resolved datasource by the canonical server-side form-data builder
    (``build_query_context_config`` -> ``build_query_context_from_form_data``,
    the same mapping the read path, the Excel export and the MCP service use),
    so it reproduces the chart's real ``buildQuery`` output rather than an
    approximation. The datasource is the importer-resolved id/type ONLY, never a
    value carried in params (authz/RLS), and the exported ``slice_id`` is
    dropped so the context binds to no foreign chart (the new row's own id is
    bound afterwards by ``_bind_synthesized_slice_id``). A per-chart derivation
    error must never abort the bundle.
    """
    if config.get("query_context"):
        return False
    try:
        params = config.get("params") or {}
        # ``params`` is a dict early in the import flow but a JSON string once
        # serialized ahead of migration; accept either so synthesis can run
        # after ``migrate_chart`` on the migrated form data.
        if isinstance(params, str):
            try:
                params = json.loads(params) or {}
            except (json.JSONDecodeError, TypeError):
                params = {}

        query_context_config = build_query_context_config(
            params,
            config["viz_type"],
            config.get("datasource_id"),
            config.get("datasource_type", "table"),
        )

        if query_context_config is not None:
            config["query_context"] = json.dumps(query_context_config)
            logger.info(
                "Synthesized query_context for imported chart %s (queryable)",
                config.get("uuid"),
            )
            return True
        logger.info(
            "Imported chart %s classified non-derivable; query_context left empty",
            config.get("uuid"),
        )
        return False
    except Exception:  # pylint: disable=broad-except
        # Non-derivable on error: leave query_context unset and keep going.
        logger.warning(
            "query_context synthesis failed for imported chart %s; "
            "importing without a query_context",
            config.get("uuid"),
        )
        return False


def _bind_synthesized_slice_id(chart: Slice) -> None:
    """
    Bind a just-synthesized ``query_context`` to the imported chart's own id.

    Synthesis runs before the row has an id and drops the exported ``slice_id``,
    so the stored context's embedded ``form_data`` carries none and the read
    path cannot resolve the chart's own cache timeout / guest-token access. Once
    ``import_from_dict`` has assigned the local id, inject it so
    ``QueryContextFactory`` resolves THIS chart at read time (#33615 review).
    Only called for contexts this importer synthesized.
    """
    raw = chart.query_context
    if not raw:
        return
    try:
        context = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return
    if isinstance(context, dict):
        chart.query_context = json.dumps(bind_slice_id(context, chart.id))


def _refuse_unportable_two_dataset_chart(config: dict[str, Any]) -> None:
    """Refuse a two-dataset chart whose Dataset B id cannot be remapped."""
    if chart_config_queries_two_datasets(config):
        raise ImportRefusedError(
            _(
                "Charts that use two datasets cannot be exported or imported yet. "
                "Dataset B is stored as a numeric id and would not remap "
                "on another instance."
            )
        )


def import_chart(
    config: dict[str, Any],
    overwrite: bool = False,
    ignore_permissions: bool = False,
    default_viewers: list[Subject] | None = None,
    annotation_layer_ids: dict[str, int] | None = None,
    chart_ids: dict[str, int] | None = None,
    pending_chart_uuids: set[str] | None = None,
) -> Slice:
    """Import a chart from a config dict, handling existing matches.

    ``pending_chart_uuids`` holds UUIDs of charts later in the same bundle.
    Annotation references to them are kept as UUIDs so that
    ``resolve_deferred_chart_annotations`` can resolve them once every chart
    in the bundle exists.

    Permission model for an existing UUID match:

    +--------------+---------------+---------------------+-----------------+
    | Existing row | overwrite arg | Caller has perms?   | Outcome         |
    +==============+===============+=====================+=================+
    | alive        | False         | (n/a)               | return existing |
    +--------------+---------------+---------------------+-----------------+
    | alive        | True          | can_write + editor  | UPDATE in place |
    +--------------+---------------+---------------------+-----------------+
    | alive        | True          | can_write,          | raise           |
    |              |               | not editor/admin    |                 |
    +--------------+---------------+---------------------+-----------------+
    | soft-deleted | False or True | can_write + editor  | restore + UPDATE|
    +--------------+---------------+---------------------+-----------------+
    | soft-deleted | False or True | can_write,          | raise           |
    |              |               | not editor/admin    |                 |
    +--------------+---------------+---------------------+-----------------+
    | soft-deleted | False or True | not can_write       | raise (Case B)  |
    +--------------+---------------+---------------------+-----------------+

    Re-importing a soft-deleted UUID is implicitly a restore-with-update:
    the user is bringing the chart back by uploading it again. We apply
    the same editorship check as the explicit overwrite path so non-editors
    cannot resurrect via re-import, and we raise rather than silently
    returning a soft-deleted row to callers without write permission
    (which would let them reattach dashboards to a deleted chart).
    """
    _refuse_unportable_two_dataset_chart(config)

    can_write = ignore_permissions or security_manager.can_access("can_write", "Chart")
    # `user` is None for background / example-loader paths (no Flask request
    # user). Combined with ``can_write=True`` (typically from
    # ``ignore_permissions=True``), the editorship checks in the restore /
    # overwrite branches below are intentionally skipped because the caller has
    # already established trust at the command level.
    user = get_user()

    if existing := find_existing_for_import(Slice, config["uuid"]):
        if existing_chart := _prepare_existing_chart_for_import(
            existing,
            config,
            overwrite,
            can_write,
            user,
        ):
            return existing_chart
    elif not can_write:
        raise ForbiddenError(
            "Chart doesn't exist and user doesn't have permission to create charts"
        )

    filter_chart_annotations(
        config,
        annotation_layer_ids=annotation_layer_ids,
        chart_ids=chart_ids,
        pending_chart_uuids=pending_chart_uuids,
    )

    _resolve_query_context_annotations(
        config, annotation_layer_ids, chart_ids, pending_chart_uuids
    )

    # TODO (betodealmeida): move this logic to import_from_dict
    config["params"] = json.dumps(config["params"])

    # migrate old viz types to new ones
    config = migrate_chart(config)

    # Synthesize the query_context AFTER migration so legacy viz types (e.g.
    # dual_line -> mixed_timeseries) derive their queries from the migrated
    # viz_type and params rather than the pre-migration form data (#33615
    # review). Guarded on an absent context, so a chart that shipped its own
    # query_context (already patched by migrate_chart) is never overwritten.
    synthesized_query_context = _synthesize_query_context_if_absent(config)

    extra = config.pop("extra", None)
    chart = Slice.import_from_dict(config, recursive=False, allow_reparenting=True)
    if chart.id is None:
        db.session.flush()

    # Bind a just-synthesized context to the chart's own id (now that
    # import_from_dict has assigned one) so the read path resolves THIS chart's
    # cache timeout / guest-token access rather than a foreign or absent slice.
    if synthesized_query_context:
        _bind_synthesized_slice_id(chart)

    # Only newly created charts inherit the creator's editor/viewer defaults;
    # re-importing over an existing chart (overwrite or soft-delete restore)
    # must not silently grant the importer's groups access. Mirrors the
    # dashboard importer's ``not existing`` guard.
    if not existing and user:
        from superset.subjects.utils import (
            get_default_viewers_for_new_asset,
            get_user_subject,
        )

        subj = get_user_subject(user.id)
        if subj and subj not in chart.editors:
            chart.editors.append(subj)
        # Resolved once by bulk importers and passed in; recomputed here only
        # for direct callers that omit it (one membership query per asset).
        viewers = (
            default_viewers
            if default_viewers is not None
            else get_default_viewers_for_new_asset(user.id)
        )
        for viewer in viewers:
            if viewer not in chart.viewers:
                chart.viewers.append(viewer)

    apply_extra_import_fields(chart, "chart", extra)

    return chart


def migrate_chart(config: dict[str, Any]) -> dict[str, Any]:
    """
    Used to migrate old viz types to new ones.
    """
    migrators = {
        class_.source_viz_type: class_
        for class_ in processors.__dict__.values()
        if isclass(class_)
        and issubclass(class_, MigrateViz)
        and hasattr(class_, "source_viz_type")
    }

    output = copy.deepcopy(config)
    if config["viz_type"] not in migrators:
        return output

    migrator_class = migrators[config["viz_type"]]
    required_flag = migrator_class.requires_feature_flag
    # Importing a chart isn't itself an opt-in to a target viz type that's
    # still gated off by default (see MigrateViz.requires_feature_flag) --
    # leave the chart as its original viz_type rather than silently handing
    # back one the frontend may not have registered.
    if required_flag and not feature_flag_manager.is_feature_enabled(required_flag):
        return output

    migrator = migrator_class(output["params"])
    # pylint: disable=protected-access
    migrator._pre_action()
    migrator._migrate()
    migrator._post_action()
    params = migrator.data

    params["viz_type"] = migrator.target_viz_type
    output.update(
        {
            "params": json.dumps(params),
            "viz_type": migrator.target_viz_type,
        }
    )

    # also update `query_context`
    try:
        query_context = json.loads(output.get("query_context") or "{}")
    except (json.JSONDecodeError, TypeError):
        query_context = {}
    if "form_data" in query_context:
        query_context["form_data"] = params
        output["query_context"] = json.dumps(query_context)

    return output


def _load_query_context(raw: Any) -> Any:
    try:
        return json.loads(raw) if raw else None
    except (json.JSONDecodeError, TypeError):
        return None


def get_chart_annotation_dependencies(chart_config: dict[str, Any]) -> set[str]:
    """Return UUIDs of charts referenced as annotation sources by a chart config."""
    query_context = _load_query_context(chart_config.get("query_context"))
    return {
        annotation["value"]
        for annotation_layers in get_annotation_layer_lists(
            chart_config.get("params"), query_context
        )
        for annotation in annotation_layers
        if annotation.get("sourceType") in ANNOTATION_SOURCE_TYPES_WITH_CHART_REFERENCE
        and isinstance(annotation.get("value"), str)
    }


def get_dependency_chart_uuids(
    contents: dict[str, Any],
    chart_configs: list[dict[str, Any]],
) -> set[str]:
    """
    Return UUIDs of bundled charts that weren't picked for the export, i.e. the
    ones only there as annotation sources.

    The picked charts come from ``SELECTED_CHARTS_FILE_NAME``. A bundle without
    it (or with an unreadable one) treats every chart as picked.
    """
    raw_selection = contents.get(SELECTED_CHARTS_FILE_NAME)
    if not raw_selection:
        return set()
    try:
        selection = yaml.safe_load(raw_selection)
    except yaml.YAMLError:
        logger.warning("Ignoring unreadable %s", SELECTED_CHARTS_FILE_NAME)
        return set()
    selected = (
        selection.get(SELECTED_CHARTS_KEY) if isinstance(selection, dict) else None
    )
    if not isinstance(selected, list):
        logger.warning("Ignoring malformed %s", SELECTED_CHARTS_FILE_NAME)
        return set()
    return {str(config["uuid"]) for config in chart_configs} - {
        str(chart_uuid) for chart_uuid in selected
    }


def topological_sort_charts(
    chart_configs: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Sort charts so that annotation dependencies are imported first.

    Handles multi-level dependencies (A→B→C) by iteratively resolving
    charts whose in-batch dependencies are already satisfied. Charts in a
    cycle are appended in their original order; ``import_charts`` resolves
    their references in a second pass.

    Keeping both edges of a cycle is safe at render time:
    ``QueryContextProcessor.get_viz_annotation_data`` drops the source chart's
    own annotation layers, so A -> B -> A doesn't recurse.
    """
    if len(chart_configs) <= 1:
        return chart_configs

    batch_uuids = {str(c["uuid"]) for c in chart_configs}
    sorted_refs: list[dict[str, Any]] = []
    remaining = list(chart_configs)
    resolved: set[str] = set()
    while remaining:
        next_remaining = []
        for c in remaining:
            unmet = get_chart_annotation_dependencies(c).intersection(
                batch_uuids - resolved
            )
            if not unmet:
                sorted_refs.append(c)
                resolved.add(str(c["uuid"]))
            else:
                next_remaining.append(c)
        if len(next_remaining) == len(remaining):
            logger.info(
                "Circular annotation dependency detected for charts: %s; "
                "their references are resolved after all charts are imported.",
                [c["uuid"] for c in next_remaining],
            )
            sorted_refs.extend(next_remaining)
            break
        remaining = next_remaining
    return sorted_refs


def import_charts(
    chart_configs: list[dict[str, Any]],
    overwrite: bool = False,
    default_viewers: list[Subject] | None = None,
    annotation_layer_ids: dict[str, int] | None = None,
    chart_ids: dict[str, int] | None = None,
    dependency_chart_uuids: set[str] | None = None,
) -> list[tuple[dict[str, Any], Slice]]:
    """
    Import chart configs in annotation-dependency order.

    Charts in ``dependency_chart_uuids`` are imported with ``overwrite=False``:
    an existing one is reused unchanged, like a dataset dependency.

    Charts that reference another chart of the bundle as an annotation source
    are imported after it. When the references form a cycle, the charts imported
    first keep the UUIDs of the later ones and get them resolved in a second
    pass, so both sides of the cycle keep their annotations.

    ``chart_ids`` is updated in place with the UUID-to-ID mapping of every
    imported chart. Returns ``(config, chart)`` pairs in import order.
    """
    chart_ids = {} if chart_ids is None else chart_ids
    sorted_configs = topological_sort_charts(chart_configs)
    pending_chart_uuids = {str(config["uuid"]) for config in sorted_configs}
    imported: list[tuple[dict[str, Any], Slice]] = []
    deferred: list[Slice] = []
    for config in sorted_configs:
        has_pending_refs = bool(
            get_chart_annotation_dependencies(config) & pending_chart_uuids
        )
        is_dependency = str(config["uuid"]) in (dependency_chart_uuids or set())
        chart = import_chart(
            config,
            overwrite=overwrite and not is_dependency,
            default_viewers=default_viewers,
            annotation_layer_ids=annotation_layer_ids,
            chart_ids=chart_ids,
            pending_chart_uuids=pending_chart_uuids,
        )
        chart_ids[str(chart.uuid)] = chart.id
        pending_chart_uuids.discard(str(config["uuid"]))
        imported.append((config, chart))
        if has_pending_refs:
            deferred.append(chart)

    for chart in deferred:
        resolve_deferred_chart_annotations(chart, chart_ids)

    return imported


def resolve_deferred_chart_annotations(chart: Slice, chart_ids: dict[str, int]) -> None:
    """
    Resolve chart-source annotation references still stored as UUIDs on an
    imported chart, dropping the ones that are not in ``chart_ids``.

    Charts returned unchanged by ``import_chart`` only hold integer IDs, so
    this is a no-op for them.
    """
    try:
        params = json.loads(chart.params or "{}")
    except json.JSONDecodeError:
        params = None
    query_context = _load_query_context(chart.query_context)

    if _resolve_deferred_annotation_lists(
        get_annotation_layer_lists(params, None), chart_ids, chart.uuid
    ):
        chart.params = json.dumps(params)
    if _resolve_deferred_annotation_lists(
        get_annotation_layer_lists(None, query_context), chart_ids, chart.uuid
    ):
        chart.query_context = json.dumps(query_context)


def _resolve_deferred_annotation_lists(
    annotation_lists: list[list[dict[str, Any]]],
    chart_ids: dict[str, int],
    chart_uuid: Any = None,
) -> bool:
    """Rewrite chart-source UUIDs in place; return whether anything changed."""
    changed = False
    for annotation_layers in annotation_lists:
        resolved: list[dict[str, Any]] = []
        for annotation in annotation_layers:
            value = annotation.get("value")
            if annotation.get(
                "sourceType"
            ) in ANNOTATION_SOURCE_TYPES_WITH_CHART_REFERENCE and isinstance(
                value, str
            ):
                changed = True
                if value not in chart_ids:
                    _warn_dropped_annotation(
                        chart_uuid,
                        annotation,
                        f"source chart {value} wasn't imported",
                    )
                    continue
                annotation["value"] = chart_ids[value]
            resolved.append(annotation)
        annotation_layers[:] = resolved
    return changed


def _resolve_uuid_to_id(
    uuid_value: str,
    id_map: dict[str, int] | None,
    model: type,
) -> int | None:
    """Resolve a UUID to a local integer ID using a map or DB fallback."""
    if id_map and uuid_value in id_map:
        return id_map[uuid_value]
    try:
        parsed_uuid = UUID(uuid_value)
    except ValueError:
        return None
    obj = db.session.query(model).filter_by(uuid=parsed_uuid).first()
    return obj.id if obj else None


def _warn_dropped_annotation(
    chart_uuid: Any, annotation: dict[str, Any], why: str
) -> None:
    logger.warning(
        "Import of chart %s drops annotation %r: %s",
        chart_uuid,
        annotation.get("name"),
        why,
    )


def _resolve_annotation_list(
    annotations: list[dict[str, Any]],
    annotation_layer_ids: dict[str, int] | None,
    chart_ids: dict[str, int] | None,
    pending_chart_uuids: set[str] | None = None,
    chart_uuid: Any = None,
) -> None:
    """
    Resolve UUID values to integer IDs in-place for an annotation list.

    - FORMULA: kept unchanged (no DB reference)
    - NATIVE: UUID resolved to AnnotationLayer.id
    - table/line: UUID resolved to the referenced Chart.id; UUIDs of charts
      still pending in the same bundle are kept for a later pass
    - anything else is dropped, including integer IDs from bundles exported
      before UUIDs were written, since those IDs belong to another instance

    Every dropped annotation is logged with a warning.
    """
    resolved_annotations: list[dict[str, Any]] = []
    for annotation in annotations:
        if annotation.get("annotationType") == AnnotationType.FORMULA:
            resolved_annotations.append(annotation)
            continue
        source_type = annotation.get("sourceType")
        value = annotation.get("value")
        if isinstance(value, int):
            _warn_dropped_annotation(
                chart_uuid,
                annotation,
                f"integer reference {value} from an older export points at the "
                "source instance",
            )
            continue
        if not isinstance(value, str):
            _warn_dropped_annotation(chart_uuid, annotation, "it has no reference")
            continue
        if source_type == "NATIVE":
            layer_id = _resolve_uuid_to_id(value, annotation_layer_ids, AnnotationLayer)
            if layer_id is not None:
                annotation["value"] = layer_id
                resolved_annotations.append(annotation)
            else:
                _warn_dropped_annotation(
                    chart_uuid,
                    annotation,
                    f"annotation layer {value} is neither in the bundle nor here",
                )
        elif source_type in ANNOTATION_SOURCE_TYPES_WITH_CHART_REFERENCE:
            ref_chart_id = _resolve_uuid_to_id(value, chart_ids, Slice)
            if ref_chart_id is not None:
                annotation["value"] = ref_chart_id
                resolved_annotations.append(annotation)
            elif pending_chart_uuids and value in pending_chart_uuids:
                resolved_annotations.append(annotation)
            else:
                _warn_dropped_annotation(
                    chart_uuid,
                    annotation,
                    f"source chart {value} is neither in the bundle nor here",
                )
        else:
            _warn_dropped_annotation(
                chart_uuid, annotation, f"unknown source type {source_type!r}"
            )
    annotations[:] = resolved_annotations


def _resolve_query_context_annotations(
    config: dict[str, Any],
    annotation_layer_ids: dict[str, int] | None,
    chart_ids: dict[str, int] | None,
    pending_chart_uuids: set[str] | None = None,
) -> None:
    """Resolve annotation UUIDs to IDs in query_context (in-place)."""
    query_context = _load_query_context(config.get("query_context"))
    if not isinstance(query_context, dict):
        return
    for annotation_layers in get_annotation_layer_lists(None, query_context):
        _resolve_annotation_list(
            annotation_layers,
            annotation_layer_ids,
            chart_ids,
            pending_chart_uuids,
            chart_uuid=config.get("uuid"),
        )
    config["query_context"] = json.dumps(query_context)
