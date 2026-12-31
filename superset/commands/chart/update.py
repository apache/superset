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
from dataclasses import asdict, dataclass
from datetime import datetime
from functools import partial
from typing import Any, cast, Optional, TYPE_CHECKING

from flask import g
from flask_appbuilder.models.sqla import Model
from marshmallow import ValidationError
from sqlalchemy import Table
from sqlalchemy.engine import CursorResult
from sqlalchemy.orm import lazyload
from sqlalchemy.orm.attributes import flag_modified

from superset import security_manager
from superset.commands.base import BaseCommand, UpdateMixin
from superset.commands.chart.exceptions import (
    ChartForbiddenError,
    ChartInvalidError,
    ChartNotFoundError,
    ChartQueryContextBasisChangedError,
    ChartUpdateFailedError,
    DashboardsForbiddenError,
    DashboardsNotFoundValidationError,
    DatasourceTypeUpdateRequiredValidationError,
)
from superset.commands.chart.utils import (
    raise_for_chart_datasource_access,
    raise_for_saved_query_ownership,
    resolve_trusted_secondary_for_save,
    touch_dashboards,
    validate_chart_datasource_type,
    validate_query_context_datasource,
)
from superset.commands.exceptions import DatasourceNotFoundValidationError
from superset.commands.utils import (
    compute_subjects,
    get_datasource_by_id,
    raise_if_managed_externally,
    update_tags,
    validate_tags,
)
from superset.daos.chart import ChartDAO
from superset.daos.dashboard import DashboardDAO
from superset.exceptions import SupersetSecurityException
from superset.extensions import db
from superset.models.dashboard import Dashboard
from superset.models.slice import Slice
from superset.tags.models import ObjectType
from superset.utils import json
from superset.utils.core import DatasourceType
from superset.utils.decorators import on_error, transaction
from superset.utils.schema import validate_not_whitespace_only
from superset.versioning.changes.normalization import (
    register_matching_normalization_context,
)

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from superset.connectors.sqla.models import BaseDatasource


def is_query_context_update(properties: dict[str, Any]) -> bool:
    return set(properties) == {"query_context", "query_context_generation"} and bool(
        properties.get("query_context_generation")
    )


@dataclass(frozen=True)
class ChartUpdateBasis:
    """Capture the saved inputs used to prepare a certified chart update."""

    params: str | None
    datasource_id: int | None
    datasource_type: str | None
    viz_type: str | None
    slice_name: str | None

    @classmethod
    def from_chart(cls, chart: Slice) -> "ChartUpdateBasis":
        """Snapshot values rather than retaining a mutable ORM reference."""
        return cls(
            chart.params,
            chart.datasource_id,
            chart.datasource_type,
            chart.viz_type,
            chart.slice_name,
        )


class UpdateChartCommand(UpdateMixin, BaseCommand):
    def __init__(
        self,
        model_id: int,
        data: dict[str, Any],
        normalization_changes: object = None,
        *,
        expected_basis: ChartUpdateBasis | None = None,
    ) -> None:
        self._model_id: int = model_id
        self._properties: dict[str, Any] = data.copy()
        self._model: Optional[Slice] = None
        self._normalization_changes: object = normalization_changes
        self._expected_basis: ChartUpdateBasis | None = expected_basis
        # The ``changed_on`` the caller built its query context from. Popped so
        # it is a precondition only, never a written value, and so a backfill
        # that sends it still counts as a query-context-only update.
        self._basis_changed_on: datetime | None = self._properties.pop(
            "query_context_basis_changed_on", None
        )
        # Set by ``validate`` when a query-context-only update fills in a missing
        # stored context (the case that needs no editorship): the empty value it
        # was validated against, which the write fence requires to still be there.
        self._backfill_of: dict[str, object] | None = None

    @transaction(on_error=partial(on_error, reraise=ChartUpdateFailedError))
    def run(self) -> Model:
        if self._expected_basis is not None:
            self._fence_expected_basis()
        self.validate()
        assert self._model

        if (
            self._basis_changed_on is not None
            or {
                "query_context",
                "datasource_id",
                "datasource_type",
            }
            & self._properties.keys()
        ):
            loaded_datasource: dict[str, object] = {
                "datasource_id": self._model.datasource_id,
                "datasource_type": self._model.datasource_type,
            }
            self._fence_loaded_datasource(loaded_datasource)
            if "query_context" not in self._properties and any(
                self._properties.get(key, value) != value
                for key, value in loaded_datasource.items()
            ):
                self._properties["query_context"] = None

        # Update tags
        if (tags := self._properties.pop("tags", None)) is not None:
            update_tags(ObjectType.chart, self._model.id, self._model.tags, tags)

        if self._properties.get("query_context_generation") is None:
            self._properties["last_saved_at"] = datetime.now()
            self._properties["last_saved_by"] = g.user

        if self._normalization_changes is not None and "params" in self._properties:
            register_matching_normalization_context(
                db.session,
                self._model.id,
                self._normalization_changes,
                self._model.params,
                self._properties["params"],
            )

        # Touch dashboards whose links to this chart changed to bump their audit
        # metadata (resolves #44305). Dashboards the chart was added to and
        # removed from are both affected, so their last modified state stays
        # accurate in either direction.
        if "dashboards" in self._properties:
            existing_dashboard_ids = {d.id for d in self._model.dashboards}
            requested_dashboard_ids = {d.id for d in self._properties["dashboards"]}
            affected_dashboards = [
                dashboard
                for dashboard in self._model.dashboards
                if dashboard.id not in requested_dashboard_ids
            ] + [
                dashboard
                for dashboard in self._properties["dashboards"]
                if dashboard.id not in existing_dashboard_ids
            ]
            touch_dashboards(affected_dashboards)

        # A concurrent save can replace the loaded query definition without
        # changing the datasource. Write each requested value even if it equals
        # the loaded one, so params and query_context persist as a pair.
        for key in ("params", "viz_type", "query_context"):
            if key in self._properties:
                setattr(self._model, key, self._properties[key])
                flag_modified(self._model, key)

        return ChartDAO.update(self._model, self._properties)

    def _fence_loaded_datasource(self, loaded_datasource: dict[str, object]) -> None:
        """Hold the validated datasource stable through the ORM write and commit.

        A caller that names the chart state its query context was built from also
        fences on it, so a context prepared before a same-datasource change (such
        as a version restore) cannot land after it.
        See docs/decisions/chart-query-write-consistency.md.
        """
        # A backfill accepted without editorship also requires the stored query
        # context to still be the empty one it was validated against, so it
        # cannot replace a context saved in the meantime.
        expected: dict[str, object] = {**loaded_datasource, **(self._backfill_of or {})}
        if self._basis_changed_on is None:
            # Losing that race is as expected as a stale basis, and is reported
            # the same way.
            self._fence_values(
                expected,
                ChartQueryContextBasisChangedError() if self._backfill_of else None,
            )
        else:
            self._fence_values(
                {**expected, "changed_on": self._basis_changed_on},
                ChartQueryContextBasisChangedError(),
            )

    def _fence_values(
        self,
        expected: dict[str, object],
        error: ChartUpdateFailedError | None = None,
    ) -> None:
        """Conditionally acquire the write fence without changing stored values.

        A mismatch raises ``error``, or a generic reload-and-retry failure.
        See docs/decisions/chart-query-write-consistency.md for write invariants.
        """
        table: Table = Slice.__table__
        # Core UPDATE avoids ORM history for the guard. Pin onupdate columns to
        # themselves so acquiring the fence does not change audit timestamps.
        values: dict[Any, Any] = {
            column: column for column in table.c if column.onupdate is not None
        }
        values[table.c.id] = table.c.id
        with db.session.no_autoflush:
            result: CursorResult = cast(
                CursorResult,
                db.session.execute(
                    table.update()
                    .where(
                        table.c.id == self._model_id,
                        *(
                            table.c[key].is_not_distinct_from(value)
                            for key, value in expected.items()
                        ),
                    )
                    .values(values)
                ),
            )
            if result.rowcount != 1:
                raise error or ChartUpdateFailedError(
                    "Chart changed; reload before retrying."
                )

    def _fence_expected_basis(self) -> None:
        """Reject stale preparation and hold its write fence through commit."""
        assert self._expected_basis is not None
        self._fence_values(asdict(self._expected_basis))
        with db.session.no_autoflush:
            # The locking read also escapes MySQL REPEATABLE READ snapshots.
            # Keep a strong reference until the command's normal ORM mutation.
            self._model = (
                db.session.query(Slice)
                # Lock only the chart: subquery eager loads can propagate FOR
                # UPDATE into DISTINCT queries that PostgreSQL rejects.
                .options(lazyload("*"))
                .populate_existing()
                .filter(Slice.id == self._model_id)
                .with_for_update()
                .one_or_none()
            )
        if (
            self._model is None
            or ChartUpdateBasis.from_chart(self._model) != self._expected_basis
        ):
            raise ChartUpdateFailedError("Chart changed; reload before retrying.")

    def _validate_new_dashboard_access(
        self, requested_dashboards: list[Dashboard], exceptions: list[ValidationError]
    ) -> None:
        """
        Validate user has editorship of any NEW dashboard relationships.
        Existing relationships are preserved to maintain chart editorship rights.
        """
        if not self._model:
            return

        existing_dashboard_ids = {d.id for d in self._model.dashboards}
        requested_dashboard_ids = {d.id for d in requested_dashboards}

        if new_dashboard_ids := requested_dashboard_ids - existing_dashboard_ids:
            # For NEW dashboard relationships, verify user has access first
            # to avoid leaking information about inaccessible dashboards
            accessible_dashboards = DashboardDAO.find_by_ids(list(new_dashboard_ids))
            unauthorized_dashboard_ids = new_dashboard_ids - {
                d.id for d in accessible_dashboards
            }

            if unauthorized_dashboard_ids:
                exceptions.append(DashboardsNotFoundValidationError())
                return

            for dash in accessible_dashboards:
                if dash.is_managed_externally or not security_manager.is_editor(dash):
                    raise DashboardsForbiddenError()

    def _resolve_secondary(self, exceptions: list[ValidationError]) -> None:
        """Set the trusted secondary columns from the effective params (see SIP)."""
        if self._model is None:
            raise ChartNotFoundError()
        params = self._properties.get("params", self._model.params)
        viz_type = self._properties.get("viz_type", self._model.viz_type)
        try:
            try:
                parsed = json.loads(params) if isinstance(params, str) else params
            except ValueError:
                parsed = None
            declared = resolve_trusted_secondary_for_save(
                parsed if isinstance(parsed, dict) else None, viz_type
            )
        except SupersetSecurityException as ex:
            raise ChartForbiddenError() from ex
        except ValidationError as ex:
            exceptions.append(ex)
            return
        self._properties["secondary_datasource_id"] = declared[0] if declared else None
        self._properties["secondary_datasource_type"] = (
            declared[1] if declared else None
        )

    def _validate_name(self, exceptions: list[ValidationError]) -> None:
        # Checked only when changing, as for dashboard titles: clients that
        # resend the whole chart send the stored name back, which can be blank.
        if "slice_name" not in self._properties:
            return
        assert self._model is not None
        new_name = self._properties["slice_name"]
        if new_name == self._model.slice_name:
            return
        try:
            validate_not_whitespace_only(new_name)
        except ValidationError as ex:
            exceptions.append(ValidationError(ex.messages, field_name="slice_name"))

    def _validate_query_context_datasource(
        self, exceptions: list[ValidationError]
    ) -> None:
        """
        Ensure a submitted query context targets the effective datasource.

        That is the datasource this update selects, or else the chart's own.
        """
        if not self._model:
            return
        validate_query_context_datasource(
            self._properties.get("query_context"),
            self._properties["datasource_id"]
            if "datasource_id" in self._properties
            else self._model.datasource_id,
            self._properties.get("datasource_type") or self._model.datasource_type,
            exceptions,
        )

    def validate(self) -> None:  # noqa: C901
        exceptions: list[ValidationError] = []
        dashboard_ids = self._properties.get("dashboards")
        tag_ids: Optional[list[int]] = self._properties.get("tags")

        # A supplied type cannot clear the chart's datasource namespace.
        datasource_id = self._properties.get("datasource_id")
        datasource_type = self._properties.get("datasource_type", "")
        if (
            datasource_id is not None or "datasource_type" in self._properties
        ) and not datasource_type:
            exceptions.append(DatasourceTypeUpdateRequiredValidationError())

        # Validate/populate model exists
        self._model = ChartDAO.find_by_id(self._model_id)
        if not self._model:
            raise ChartNotFoundError()

        # Check and update editorship; when only updating query context we relax
        # editorship so background workers can save a missing context. Report
        # and thumbnail executors resolve against the schedule or the requesting
        # user, not the chart, so they are frequently not chart editors. Access
        # is still required, and replacing a context the chart already has
        # needs editorship like any other edit.
        if not is_query_context_update(self._properties):
            try:
                security_manager.raise_for_editorship(self._model)
                compute_subjects(self._model, self._properties, exceptions)
            except SupersetSecurityException as ex:
                raise ChartForbiddenError() from ex
            except ValidationError as ex:
                exceptions.append(ex)
            raise_if_managed_externally(self._model, ChartForbiddenError)
        else:
            # ``raise_for_access`` admits a guest for every chart on the dashboard
            # its token embeds, but a guest holds no write capability (see the
            # capability matrix in ``SECURITY.md``). The strict path inherits this
            # deny from ``is_editor``; this branch has to state it.
            if security_manager.is_guest_user():
                raise ChartForbiddenError()
            try:
                security_manager.raise_for_access(chart=self._model)
                if self._model.query_context:
                    # Explore and reports only send this update when the chart
                    # has no stored context; replacing one is an edit.
                    security_manager.raise_for_editorship(self._model)
                else:
                    self._backfill_of = {"query_context": self._model.query_context}
            except SupersetSecurityException as ex:
                raise ChartForbiddenError() from ex
            # The relaxed-editorship branch refuses externally managed
            # charts too: the stored query context is executable state
            # (report execution loads and runs it), so accepting a
            # client-supplied context here would let an editor change a
            # managed chart's behavior -- the bypass this gate closes.
            # Explore fires this save in the background when the chart is
            # opened; for a managed chart that background call gets a 403
            # it ignores.
            raise_if_managed_externally(self._model, ChartForbiddenError)

        # Keep any submitted query context bound to the chart's datasource on
        # both paths, so a saved context cannot target an unrelated one.
        self._validate_query_context_datasource(exceptions)
        self._validate_name(exceptions)

        if (
            not datasource_type
            and self._model.datasource_type == DatasourceType.SEMANTIC_VIEW
        ):
            try:
                validate_chart_datasource_type(self._model.datasource_type)
            except ValidationError as ex:
                exceptions.append(ex)

        # Re-derive the trusted secondary only when the params or viz type change;
        # otherwise the saved columns stay as they are.
        if "params" in self._properties or "viz_type" in self._properties:
            self._resolve_secondary(exceptions)

        # validate tags
        try:
            validate_tags(ObjectType.chart, self._model.tags, tag_ids)
        except ValidationError as ex:
            exceptions.append(ex)

        # Validate/Populate datasource
        # An empty datasource_type was already flagged above via
        # DatasourceTypeUpdateRequiredValidationError; skip this block so
        # we don't clobber that message with DatasourceTypeInvalidError.
        if datasource_type:
            try:
                validate_chart_datasource_type(datasource_type)
                # A type-only change still selects a different datasource namespace.
                effective_id: int | None = (
                    datasource_id
                    if "datasource_id" in self._properties
                    else self._model.datasource_id
                )
                if effective_id is None:
                    raise DatasourceNotFoundValidationError()
                datasource: BaseDatasource = get_datasource_by_id(
                    effective_id, datasource_type
                )
                self._properties["datasource_name"] = datasource.name
                raise_for_saved_query_ownership(datasource)
                raise_for_chart_datasource_access(datasource)
            except SupersetSecurityException as ex:
                raise ChartForbiddenError() from ex
            except ValidationError as ex:
                exceptions.append(ex)

        # Validate/Populate dashboards only if it's a list
        if dashboard_ids is not None:
            # First, verify all requested dashboards exist
            dashboards = DashboardDAO.find_by_ids(
                dashboard_ids,
                skip_base_filter=True,
            )
            if len(dashboards) != len(dashboard_ids):
                exceptions.append(DashboardsNotFoundValidationError())
            else:
                # Then, validate user has access to any NEW dashboard relationships
                self._validate_new_dashboard_access(dashboards, exceptions)
            self._properties["dashboards"] = dashboards

        if exceptions:
            raise ChartInvalidError(exceptions=exceptions)
