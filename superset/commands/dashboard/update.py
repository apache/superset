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
import textwrap
from collections.abc import Callable
from datetime import datetime
from functools import partial
from typing import Any, Optional

from flask import current_app
from flask_appbuilder.models.sqla import Model
from marshmallow import ValidationError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm.attributes import flag_modified

from superset import db, is_feature_enabled, security_manager
from superset.commands.base import BaseCommand, UpdateMixin
from superset.commands.dashboard.exceptions import (
    DashboardChartCustomizationsUpdateFailedError,
    DashboardColorsConfigUpdateFailedError,
    DashboardForbiddenError,
    DashboardInvalidError,
    DashboardNativeFiltersUpdateFailedError,
    DashboardNotFoundError,
    DashboardRefreshPolicyInvalidError,
    DashboardSlugExistsValidationError,
    DashboardTimeRangeLimitsShapeError,
    DashboardUpdateFailedError,
)
from superset.commands.soft_delete_collisions import (
    raise_for_soft_deleted_slug_collision,
)
from superset.commands.utils import (
    compute_subjects,
    raise_if_managed_externally,
    update_tags,
    validate_tags,
)
from superset.daos.dashboard import DashboardDAO, reconcile_position_json
from superset.daos.report import ReportScheduleDAO
from superset.dashboards.refresh_policy import (
    check_refresh_policy_on_save,
    log_refresh_policy_change,
    merge_stored_policy,
    POLICY_KEY,
    stored_metadata,
)
from superset.dashboards.schemas import validate_css
from superset.exceptions import SupersetSecurityException
from superset.extensions import feature_flag_manager
from superset.models.dashboard import Dashboard
from superset.reports.models import ReportSchedule
from superset.subjects.types import SubjectType
from superset.tags.models import ObjectType
from superset.time_range_limits.policy import (
    FEATURE_FLAG as TIME_RANGE_LIMITS_FLAG,
    json_text_limits_problems,
    limits_errors,
    stored_limits,
)
from superset.time_range_limits.save_check import filter_default_errors
from superset.utils import json
from superset.utils.core import remove_duplicates, send_email_smtp
from superset.utils.decorators import on_error, transaction
from superset.utils.schema import validate_not_whitespace_only

logger = logging.getLogger(__name__)


class UpdateDashboardCommand(UpdateMixin, BaseCommand):
    #: Ordinary edits of an externally managed dashboard are refused
    #: server-side (see ``raise_if_managed_externally``).
    #: ``UpdateDashboardColorsConfigCommand`` flips this off so background
    #: colors sync keeps working while a dashboard is merely viewed -- but
    #: only for derived color values; its validate() override refuses
    #: changes to the authoritative inputs.
    _refuses_externally_managed: bool = True

    #: Superset-local fields not owned by the external source of truth: the
    #: publish toggle is local visibility state (which authorized viewers
    #: see the dashboard), not dashboard content, so an update touching
    #: ONLY these fields passes the managed-externally gate.
    _MANAGED_LOCAL_ONLY_FIELDS: frozenset[str] = frozenset({"published"})

    def __init__(self, model_id: int, data: dict[str, Any]):
        self._model_id = model_id
        self._properties = data.copy()
        self._model: Optional[Dashboard] = None

    @transaction(on_error=partial(on_error, reraise=DashboardUpdateFailedError))
    def run(self) -> Model:
        self._model, self._properties = self._pair_from_validate()
        assert self._model is not None
        old_policy = stored_metadata(self._model.json_metadata).get(POLICY_KEY)
        # Suppress autoflush during the update body so that Continuum's
        # before_flush baseline listener does not fire mid-operation while
        # the session is only partially populated.
        with db.session.no_autoflush:
            self.process_tab_diff()
            self.process_native_filter_diff()

            # Update tags
            if (tags := self._properties.pop("tags", None)) is not None:
                update_tags(
                    ObjectType.dashboard, self._model.id, self._model.tags, tags
                )

            # ``set_dash_metadata`` merges the incoming metadata against
            # ``dashboard.params_dict`` (the *stored* ``json_metadata``) to
            # preserve fields the caller omitted. Routing ``json_metadata``
            # through the generic attribute update below would overwrite
            # that stored value before the merge ever sees it, silently
            # collapsing the merge into a no-op and resetting any omitted
            # field to its default -- so it is excluded here and applied
            # exclusively via ``set_dash_metadata``.
            json_metadata = self._properties.get("json_metadata")
            metadata: dict[str, Any] | None = (
                json.loads(json_metadata) if json_metadata else None
            )

            # Re-serialize position_json to escape 4-byte Unicode characters,
            # and reconcile it against membership: a layout node referencing a
            # chart that no longer resolves to any Slice row (hard-deleted) is
            # swapped for a placeholder so ``position_json`` cannot keep
            # accumulating dangling chart references.
            #
            # Precedence: when ``json_metadata`` carries a non-null ``positions``
            # (the frontend always sends them there), ``set_dash_metadata``
            # reconciles those and overwrites ``position_json`` from them, so a
            # raw ``position_json`` field sent alongside is superseded and
            # reconciling it here would be dead work — including its membership
            # query. The test mirrors ``set_dash_metadata``'s own
            # (``data.get("positions") is not None``): a present-but-null
            # ``positions`` makes it skip the layout entirely, so the raw field
            # must still be reconciled here or a dangling layout would be
            # written as-is. A non-member chart the caller cannot read is
            # repaired like a missing one, as ``set_dash_metadata`` does.
            metadata_carries_positions: bool = (
                isinstance(metadata, dict) and metadata.get("positions") is not None
            )
            position_json: str | None
            if position_json := self._properties.get("position_json"):
                positions: object = json.loads(position_json)
                if not metadata_carries_positions:
                    reconcile_position_json(
                        positions, self._model.id, hide_unreadable=True
                    )
                # The raw field is flushed before metadata replaces it, so
                # escape it even when its layout will be superseded.
                self._properties["position_json"] = json.dumps(positions)

            dashboard = DashboardDAO.update(
                self._model,
                {k: v for k, v in self._properties.items() if k != "json_metadata"},
            )
            # See CreateDashboardCommand.run: translate a slug collision
            # with a soft-deleted dashboard (full-constraint dialects) into
            # restore guidance; anything else re-raises unchanged.
            try:
                db.session.flush()
            except IntegrityError as ex:
                db.session.rollback()  # pylint: disable=consider-using-transaction
                raise_for_soft_deleted_slug_collision(self._properties.get("slug"), ex)
                raise
            if metadata is not None:
                DashboardDAO.set_dash_metadata(dashboard, data=metadata)
        if is_feature_enabled("AUTO_REFRESH_POLICY"):
            metadata = stored_metadata(dashboard.json_metadata)
            if POLICY_KEY in metadata and metadata[POLICY_KEY] is None:
                metadata.pop(POLICY_KEY)
                dashboard.json_metadata = json.dumps(metadata)
        log_refresh_policy_change(
            dashboard.id,
            old_policy,
            stored_metadata(dashboard.json_metadata).get(POLICY_KEY),
            "put",
        )
        return dashboard

    def validate(  # type: ignore[override]
        self,
    ) -> tuple[Dashboard, dict[str, Any]]:
        return self._validated_model_and_properties()

    def _pair_from_validate(self) -> tuple[Dashboard, dict[str, Any]]:
        """Run ``validate()`` and return the dashboard and payload it checked.

        ``validate()`` stays the extension point, so a subclass that only
        overrides it still has those checks run. A built-in ``validate()``
        returns the checked pair, and ``run()`` uses that pair.
        """
        validated = self.validate()
        if validated is None:
            return self._validated_model_and_properties()
        return validated

    def _validated_model_and_properties(  # noqa: C901
        self,
    ) -> tuple[Dashboard, dict[str, Any]]:
        """Load the dashboard and check the update without storing either.

        ``compute_subjects`` fills editors and viewers on a copy of the
        submitted payload. ``self._properties`` stays the payload the command
        was constructed with.
        """
        properties = dict(self._properties)
        exceptions: list[ValidationError] = []
        slug: Optional[str] = properties.get("slug")
        tag_ids: Optional[list[int]] = properties.get("tags")

        model = DashboardDAO.find_by_id(self._model_id)
        if not model:
            raise DashboardNotFoundError()
        try:
            security_manager.raise_for_editorship(model)
        except SupersetSecurityException as ex:
            raise DashboardForbiddenError() from ex

        if self._refuses_externally_managed and not (
            properties and set(properties) <= self._MANAGED_LOCAL_ONLY_FIELDS
        ):
            raise_if_managed_externally(model, DashboardForbiddenError)

        if not DashboardDAO.validate_update_slug_uniqueness(self._model_id, slug):
            exceptions.append(DashboardSlugExistsValidationError())

        compute_subjects(model, properties, exceptions)

        try:
            validate_tags(ObjectType.dashboard, model.tags, tag_ids)
        except ValidationError as ex:
            exceptions.append(ex)

        # A dashboard PUT resends the full object on every save, so only
        # validate css when it's actually changing -- otherwise a dashboard
        # whose existing css predates this check (or was imported without
        # going through it) becomes uneditable for unrelated changes like a
        # rename or a chart move.
        if "css" in properties:
            new_css = properties["css"]
            if new_css != model.css:
                try:
                    validate_css(new_css)
                except ValidationError as ex:
                    # Re-key under "css" -- validate_css() raises with the
                    # default "_schema" field_name, since it's also used as
                    # a marshmallow field validator elsewhere, where
                    # marshmallow assigns the field name itself regardless
                    # of what's set here.
                    exceptions.append(ValidationError(ex.messages, field_name="css"))

        self._validate_title(model, properties, exceptions)
        incoming = properties.get("json_metadata")
        if incoming and is_feature_enabled("AUTO_REFRESH_POLICY"):
            DashboardDAO.refresh_metadata_for_validation(model)
        self._validate_limits(model, properties, exceptions)
        self._validate_refresh_policy(model, properties, exceptions)
        if exceptions:
            raise DashboardInvalidError(exceptions=exceptions)

        self._validate_layout_chart_nodes(model, properties)
        return model, properties

    def _validate_title(
        self,
        model: Dashboard,
        properties: dict[str, Any],
        exceptions: list[ValidationError],
    ) -> None:
        # Checked only when changing, like css: the dashboard header resends the
        # stored title on every save, and that title can already be blank.
        if "dashboard_title" not in properties:
            return
        new_title = properties["dashboard_title"]
        if new_title == model.dashboard_title:
            return
        try:
            validate_not_whitespace_only(new_title)
        except ValidationError as ex:
            exceptions.append(
                ValidationError(ex.messages, field_name="dashboard_title")
            )

    def _validate_refresh_policy(
        self,
        model: Dashboard,
        properties: dict[str, Any],
        exceptions: list[ValidationError],
    ) -> None:
        stored = stored_metadata(model.json_metadata)
        submitted: dict[str, Any] = {}
        metadata = stored.copy()
        if incoming := properties.get("json_metadata"):
            submitted = json.loads(incoming)
            # Keep the original keys for validation, including explicit echoes.
            metadata.update(submitted)
            if POLICY_KEY in submitted and merge_stored_policy(
                metadata, stored.get(POLICY_KEY)
            ):
                properties["json_metadata"] = json.dumps(
                    {**submitted, POLICY_KEY: metadata[POLICY_KEY]}
                )
        if errors := check_refresh_policy_on_save(metadata, stored, submitted):
            raise DashboardRefreshPolicyInvalidError(exceptions, errors)

    def _validate_limits(
        self,
        model: Dashboard,
        properties: dict[str, Any],
        exceptions: list[ValidationError],
    ) -> None:
        # Partial writers (filters, customizations, colours) send no json_metadata.
        # An omitted or null key has no policy to check: the update merges
        # json_metadata, so omitted keeps the stored value and null removes it.
        if not (json_metadata := properties.get("json_metadata")):
            return
        shape, errors = json_text_limits_problems(
            json_metadata,
            stored_limits(model.json_metadata),
            "dashboard",
            "json_metadata.time_range_limits",
        )
        if shape:
            raise DashboardTimeRangeLimitsShapeError(
                exceptions=[ValidationError(shape)]
            )
        if errors:
            exceptions.append(ValidationError(errors))

    def _validate_layout_chart_nodes(
        self, model: Dashboard, properties: dict[str, Any]
    ) -> None:
        """Refuse a malformed layout chart node or a new native-filter target
        the caller cannot read before ``run`` deactivates reports and emails
        their owners."""
        json_metadata: str | None
        positions: object
        if json_metadata := properties.get("json_metadata"):
            metadata: object = json.loads(json_metadata)
            if isinstance(metadata, dict) and isinstance(
                positions := metadata.get("positions"), dict
            ):
                DashboardDAO.validate_layout_chart_nodes(positions)
            if isinstance(metadata, dict) and "native_filter_configuration" in metadata:
                DashboardDAO.validate_native_filter_targets(
                    model, metadata["native_filter_configuration"]
                )

    @staticmethod
    def _send_deactivated_report_email(
        report: ReportSchedule, description: str
    ) -> None:
        html_content = textwrap.dedent(
            f"""
                <html>
                <head>
                    <style type="text/css">
                    table, th, td {{
                        border-collapse: collapse;
                        border-color: rgb(200, 212, 227);
                        color: rgb(42, 63, 95);
                        padding: 4px 8px;
                    }}
                    .image{{
                        margin-bottom: 18px;
                    }}
                    </style>
                </head>
                <body>
                    <div>{description}</div>
                    <br>
                </body>
                </html>
                """
        )
        for editor in report.editors:
            if editor.type == SubjectType.USER and editor.user:
                if email := editor.user.email:
                    send_email_smtp(
                        to=email,
                        subject=f"[Report: {report.name}] Deactivated",
                        html_content=html_content,
                        config=current_app.config,
                    )

    def _reports_on_this_dashboard(
        self,
        finder: Callable[[str], list[ReportSchedule]],
        keys: list[str],
    ) -> list[ReportSchedule]:
        """Reports referencing any of ``keys`` that belong to this dashboard.

        A single report can reference several ``keys``, hence the
        de-duplication by id.
        """
        dashboard_id = self._model.id  # type: ignore
        return remove_duplicates(
            (
                report
                for key in keys
                for report in finder(key)
                if report.dashboard_id == dashboard_id
            ),
            key=lambda report: report.id,
        )

    @staticmethod
    def _report_uses_tab(report: ReportSchedule, tab_id: str) -> bool:
        """Whether the report is anchored to exactly ``tab_id``.

        The DAO lookup is a substring scan, so ``TAB-1`` also surfaces reports
        anchored to ``TAB-10``; the parsed anchor settles it.
        """
        dashboard_state = report.extra.get("dashboard")
        anchor = (
            dashboard_state.get("anchor") if isinstance(dashboard_state, dict) else None
        )
        if not isinstance(anchor, str):
            return False
        try:
            anchors = json.loads(anchor)
        except json.JSONDecodeError:
            # A bare (non-JSON-list) anchor names a single tab.
            return anchor == tab_id
        if isinstance(anchors, list):
            return tab_id in anchors
        return anchor == tab_id

    @staticmethod
    def _report_uses_native_filter(report: ReportSchedule, filter_id: str) -> bool:
        """Whether the report carries a filter whose id is exactly ``filter_id``.

        Ignores occurrences of the id elsewhere in ``extra_json`` (for example
        inside a filter value).
        """
        dashboard_state = report.extra.get("dashboard")
        native_filters = (
            dashboard_state.get("nativeFilters")
            if isinstance(dashboard_state, dict)
            else None
        )
        if not isinstance(native_filters, list):
            return False
        return any(
            isinstance(native_filter, dict)
            and native_filter.get("nativeFilterId") == filter_id
            for native_filter in native_filters
        )

    def _deactivate_reports(
        self,
        finder: Callable[[str], list[ReportSchedule]],
        uses: Callable[[ReportSchedule, str], bool],
        keys: list[str],
        description: str,
    ) -> None:
        """Deactivate and notify the reports on this dashboard that use a key."""
        reports = remove_duplicates(
            (
                report
                for key in keys
                for report in self._reports_on_this_dashboard(finder, [key])
                if uses(report, key)
            ),
            key=lambda report: report.id,
        )
        for report in reports:
            ReportScheduleDAO.update(report, {"active": False})
            try:
                self._send_deactivated_report_email(report, description)
            except Exception:  # pylint: disable=broad-except
                # The notice is best effort: a mail outage must not undo the
                # dashboard save or leave the report active.
                logger.exception(
                    "Failed to email the editors of deactivated report %s",
                    report.id,
                )

    def process_tab_diff(self) -> None:
        def find_deleted_tabs() -> list[str]:
            # The dashboard UI sends the layout in ``json_metadata.positions``;
            # the same precedence is applied by ``set_dash_metadata``.
            position: object = None
            if json_metadata := self._properties.get("json_metadata"):
                metadata = json.loads(json_metadata)
                if isinstance(metadata, dict):
                    position = metadata.get("positions")
            if position is None:
                position_json = self._properties.get("position_json", "")
                if not position_json:
                    return []
                position = json.loads(position_json)
            # ``tabs`` always answers with both keys, even for a layout it
            # could not walk, so an empty ``all_tabs`` needs no guard of its
            # own: nothing is diffed against the new layout.
            current_tabs = self._model.tabs  # type: ignore
            # The layout is validated as parseable JSON, not as an object; a
            # non-dict layout (``"[]"``/``"null"``/scalar) has no tabs to diff
            # and must not raise on ``tab not in position``.
            if not isinstance(position, dict):
                return []
            return [tab for tab in current_tabs["all_tabs"] if tab not in position]

        description = textwrap.dedent(
            """
            The dashboard tab used in this report has been deleted and your report has been deactivated.
            Please update your report settings to remove or change the tab used.
            """  # noqa: E501
        )
        self._deactivate_reports(
            ReportScheduleDAO.find_by_extra_metadata,
            self._report_uses_tab,
            find_deleted_tabs(),
            description,
        )

    def _stored_native_filter_ids(self) -> set[str]:
        """Ids of the native filters currently stored on the dashboard."""
        try:
            metadata = json.loads(self._model.json_metadata or "{}")  # type: ignore
        except (json.JSONDecodeError, TypeError):
            return set()
        if not isinstance(metadata, dict):
            return set()
        return {
            f["id"]
            for f in (metadata.get("native_filter_configuration") or [])
            if isinstance(f, dict) and "id" in f
        }

    def _deactivate_reports_on_deleted_filters(
        self, deleted_filter_ids: list[str]
    ) -> None:
        description = textwrap.dedent(
            """
            The dashboard filter used in this report has been deleted and your report has not been sent.
            Please update your report settings to remove or change the filter used.
            """  # noqa: E501
        )
        self._deactivate_reports(
            ReportScheduleDAO.find_by_native_filter_id,
            self._report_uses_native_filter,
            deleted_filter_ids,
            description,
        )

    def process_native_filter_diff(self) -> None:
        def find_deleted_native_filter_ids() -> list[str]:
            new_json_metadata = self._properties.get("json_metadata", "")
            if not new_json_metadata:
                return []
            new_metadata = json.loads(new_json_metadata)
            if "native_filter_configuration" not in new_metadata:
                return []
            new_filter_ids = {
                f["id"]
                for f in (new_metadata.get("native_filter_configuration") or [])
                if "id" in f
            }
            return list(self._stored_native_filter_ids() - new_filter_ids)

        self._deactivate_reports_on_deleted_filters(find_deleted_native_filter_ids())


class UpdateDashboardNativeFiltersCommand(UpdateDashboardCommand):
    def __init__(
        self,
        model_id: int,
        data: dict[str, Any],
        *,
        expected_metadata: str | None = None,
    ) -> None:
        """Optionally reject writes built from a stale dashboard snapshot."""
        super().__init__(model_id, data)
        self._expected_metadata = expected_metadata

    @transaction(
        on_error=partial(on_error, reraise=DashboardNativeFiltersUpdateFailedError)
    )
    def run(self) -> Model:
        self._model, self._properties = self._pair_from_validate()
        assert self._model

        # Diff the stored ids against the result rather than trusting the
        # payload's ``deleted`` list: an id in both ``deleted`` and ``modified``
        # survives, and a ``reordered`` list silently drops filters it omits.
        ids_before = self._stored_native_filter_ids()

        with db.session.no_autoflush:
            configuration = DashboardDAO.update_native_filters_config(
                self._model, self._properties
            )

            if self._expected_metadata is not None:
                # Lock the row before comparing the snapshot. A no-op UPDATE
                # also works on databases without SELECT FOR UPDATE, retaining
                # the lock through the ORM flush and commit without bypassing
                # metadata history/version hooks. Compare in Python so database
                # collations cannot hide case-only changes in filter IDs.
                query = db.session.query(Dashboard).filter(
                    Dashboard.id == self._model_id
                )
                matched = query.update(
                    {Dashboard.json_metadata: Dashboard.json_metadata},
                    synchronize_session=False,
                )
                stored_metadata = (
                    query.with_entities(Dashboard.json_metadata)
                    .with_for_update()
                    .scalar()
                )
                if matched != 1 or (stored_metadata or "") != self._expected_metadata:
                    raise DashboardNativeFiltersUpdateFailedError(
                        "Dashboard changed during native filter validation; "
                        "re-read the dashboard and retry."
                    )

        ids_after = self._stored_native_filter_ids()
        self._deactivate_reports_on_deleted_filters(sorted(ids_before - ids_after))
        return configuration

    def _validated_model_and_properties(self) -> tuple[Dashboard, dict[str, Any]]:
        """Apply the update checks, then the native-filter time-range limits."""
        model, properties = super()._validated_model_and_properties()
        if not feature_flag_manager.is_feature_enabled(TIME_RANGE_LIMITS_FLAG):
            return model, properties
        stored = {
            native_filter.get("id"): native_filter
            for native_filter in model.params_dict.get("native_filter_configuration")
            or []
            if isinstance(native_filter, dict)
        }
        deleted = set(properties.get("deleted") or [])
        edited = [
            native_filter
            for native_filter in properties.get("modified") or []
            if not _only_drops_deleted_parents(
                native_filter,
                stored.get(native_filter.get("id"))
                if isinstance(native_filter, dict)
                else None,
                deleted,
            )
        ]
        if errors := filter_default_errors(model, edited, datetime.now()):
            raise DashboardInvalidError(
                exceptions=[ValidationError(limits_errors("modified", errors))]
            )
        return model, properties


def _only_drops_deleted_parents(
    native_filter: Any, stored: dict[str, Any] | None, deleted: set[str]
) -> bool:
    """
    Whether ``native_filter`` is its stored copy with only parents removed, all of
    them deleted in the same request: the cascade cleanup of a parent removal,
    which leaves the filter's default as it was stored.
    """
    if not isinstance(native_filter, dict) or stored is None:
        return False
    parents = native_filter.get("cascadeParentIds") or []
    stored_parents = stored.get("cascadeParentIds") or []
    if not isinstance(parents, list) or not isinstance(stored_parents, list):
        return False
    rest = {k: v for k, v in native_filter.items() if k != "cascadeParentIds"}
    stored_rest = {k: v for k, v in stored.items() if k != "cascadeParentIds"}
    return (
        rest == stored_rest
        and parents != stored_parents
        and parents
        == [
            parent
            for parent in stored_parents
            if not (isinstance(parent, str) and parent in deleted)
        ]
    )


class UpdateDashboardChartCustomizationsCommand(UpdateDashboardCommand):
    @transaction(
        on_error=partial(
            on_error, reraise=DashboardChartCustomizationsUpdateFailedError
        )
    )
    def run(self) -> Model:
        model, properties = self._pair_from_validate()
        return DashboardDAO.update_chart_customizations_config(model, properties)


class UpdateDashboardColorsConfigCommand(UpdateDashboardCommand):
    # The blanket gate is skipped so background colors sync (fired while a
    # dashboard is merely viewed) keeps working for externally managed
    # dashboards -- but only for the DERIVED color values. The authoritative
    # inputs are the dashboard's real content, owned by the external source
    # of truth; validate() refuses a payload that would change them.
    _refuses_externally_managed = False

    #: json_metadata keys a colors-config save may NOT change on an
    #: externally managed dashboard. The other accepted keys
    #: (color_scheme_domain, shared_label_colors, map_label_colors) are
    #: derived from these plus chart state (see
    #: DashboardDAO.update_colors_config).
    _AUTHORITATIVE_COLOR_KEYS: tuple[str, ...] = ("color_scheme", "label_colors")

    def __init__(
        self, model_id: int, data: dict[str, Any], mark_updated: bool = True
    ) -> None:
        super().__init__(model_id, data)
        self._mark_updated = mark_updated

    def validate(  # type: ignore[override]
        self,
    ) -> tuple[Dashboard, dict[str, Any]]:
        return self._validated_model_and_properties()

    def _validated_model_and_properties(self) -> tuple[Dashboard, dict[str, Any]]:
        """Load the dashboard and refuse authoritative color edits when managed."""
        model, properties = super()._validated_model_and_properties()
        # Compare authoritative colors against the same locked state we merge.
        DashboardDAO.lock_metadata(model)
        if model.is_managed_externally and self._changes_authoritative_colors(
            model, properties
        ):
            raise DashboardForbiddenError()
        return model, properties

    def _changes_authoritative_colors(
        self, model: Dashboard, properties: dict[str, Any]
    ) -> bool:
        """Whether the payload changes the EFFECTIVE authoritative colors.

        Compared by effective state, not raw metadata bytes: an absent
        key, an explicit null, and an empty value ("" / {}) all encode
        the same authoritative color state — none. Background sync sends only derived
        colors. Older clients may include an empty ``label_colors`` map
        when viewing a dashboard without custom colors. Treating that as
        a change would reject their sync on managed dashboards.
        """
        metadata = json.loads(model.json_metadata or "{}")

        def effective(value: Any) -> Any:
            return None if value in (None, "", {}) else value

        return any(
            key in properties
            and effective(properties[key]) != effective(metadata.get(key))
            for key in self._AUTHORITATIVE_COLOR_KEYS
        )

    @transaction(
        on_error=partial(on_error, reraise=DashboardColorsConfigUpdateFailedError)
    )
    def run(self) -> Model:
        self._model, self._properties = self._pair_from_validate()
        assert self._model

        DashboardDAO.merge_colors_config(self._model, self._properties)

        if not self._mark_updated and db.session.is_modified(self._model):
            # Pin the locked audit time in the metadata UPDATE, keeping the lock
            # until the transaction commits without exposing an intermediate time.
            flag_modified(self._model, "changed_on")

        return self._model
