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
"""A collection of ORM sqlalchemy models for Superset"""

import logging
from collections.abc import Mapping
from typing import Any, Optional

import rison
from flask_appbuilder import Model
from flask_appbuilder.models.decorators import renders
from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    event,
    Float,
    ForeignKey,
    Index,
    inspect,
    Integer,
    String,
    Text,
)
from sqlalchemy.engine import Connection
from sqlalchemy.orm import backref, Mapper, relationship
from sqlalchemy.schema import UniqueConstraint
from sqlalchemy_utils import UUIDType

from superset.models.core import Database
from superset.models.dashboard import Dashboard
from superset.models.helpers import AuditMixinNullable, ExtraJSONMixin
from superset.models.slice import Slice
from superset.reports.types import ReportScheduleExtra
from superset.subjects.models import report_schedule_editors, Subject
from superset.tasks.cron_util import get_cron_description
from superset.utils import json
from superset.utils.backports import StrEnum
from superset.utils.core import MediumText

logger = logging.getLogger(__name__)

metadata = Model.metadata  # pylint: disable=no-member


class ReportScheduleType(StrEnum):
    ALERT = "Alert"
    REPORT = "Report"


class ReportScheduleValidatorType(StrEnum):
    """Validator types for alerts"""

    NOT_NULL = "not null"
    OPERATOR = "operator"


class ReportRecipientType(StrEnum):
    EMAIL = "Email"
    SLACK = "Slack"
    SLACKV2 = "SlackV2"
    WEBHOOK = "Webhook"
    TEAMS = "Teams"


class ReportState(StrEnum):
    SUCCESS = "Success"
    WORKING = "Working"
    ERROR = "Error"
    NOOP = "Not triggered"
    GRACE = "On Grace"
    RETRYING = "Retrying"


class ReportDataFormat(StrEnum):
    PDF = "PDF"
    PNG = "PNG"
    CSV = "CSV"
    XLSX = "XLSX"
    TEXT = "TEXT"
    # (Alerts only) Deliver the notification without any attachment
    NONE = "NONE"

    @classmethod
    def tabular(cls: type["ReportDataFormat"]) -> set["ReportDataFormat"]:
        """Formats produced from tabular chart data via the chart export path."""
        return {cls.CSV, cls.XLSX}


class ReportConfigKey(StrEnum):
    """
    Keys of the global Alerts & Reports configuration stored in ``key_value``.

    A missing key in the stored settings document means "not configured",
    in which case the effective value falls back to the application config or
    feature flag (see ``ReportConfigDAO.get_effective_config``).
    """

    # Migrated from the ``ALERTS_ATTACH_REPORTS`` FF.
    ALERTS_ATTACH_REPORTS = "alerts_attach_reports"
    # Migrated from the ``DATE_FORMAT_IN_EMAIL_SUBJECT`` FF.
    DATE_FORMAT_IN_EMAIL_SUBJECT = "date_format_in_email_subject"
    # Migrated from ``ALERT_MINIMUM_INTERVAL`` (seconds).
    ALERT_MINIMUM_INTERVAL = "alert_minimum_interval"
    # Migrated from ``REPORT_MINIMUM_INTERVAL`` (seconds).
    REPORT_MINIMUM_INTERVAL = "report_minimum_interval"
    # Only e-mail addresses belonging to existing users are accepted as recipients.
    LIMIT_RECIPIENTS_TO_USERS = "limit_recipients_to_users"
    # Allow-list of e-mail domains accepted as recipients (empty = any domain).
    ALLOWED_EMAIL_DOMAINS = "allowed_email_domains"


class ReportCreationMethod(StrEnum):
    CHARTS = "charts"
    DASHBOARDS = "dashboards"
    ALERTS_REPORTS = "alerts_reports"


class ReportSourceFormat(StrEnum):
    CHART = "chart"
    DASHBOARD = "dashboard"


class ReportSchedule(AuditMixinNullable, ExtraJSONMixin, Model):
    """
    Report Schedules, supports alerts and reports
    """

    __tablename__ = "report_schedule"
    __table_args__ = (UniqueConstraint("name", "type"),)

    id = Column(Integer, primary_key=True)
    type = Column(String(50), nullable=False)
    name = Column(String(150), nullable=False)
    description = Column(Text)
    context_markdown = Column(Text)
    active = Column(Boolean, default=True, index=True)
    crontab = Column(String(1000), nullable=False)
    creation_method = Column(
        String(255), server_default=ReportCreationMethod.ALERTS_REPORTS
    )
    timezone = Column(String(100), default="UTC", nullable=False)
    report_format = Column(String(50), default=ReportDataFormat.PNG)
    sql = Column(MediumText())
    # (Alerts/Reports) M-O to chart
    chart_id = Column(Integer, ForeignKey("slices.id"), nullable=True)
    chart = relationship(Slice, backref="report_schedules", foreign_keys=[chart_id])
    # (Alerts/Reports) M-O to dashboard
    dashboard_id = Column(Integer, ForeignKey("dashboards.id"), nullable=True)
    dashboard = relationship(
        Dashboard, backref="report_schedules", foreign_keys=[dashboard_id]
    )
    # (Alerts) M-O to database
    database_id = Column(Integer, ForeignKey("dbs.id"), nullable=True)
    database = relationship(Database, foreign_keys=[database_id])
    editors = relationship(
        Subject,
        secondary=report_schedule_editors,
        passive_deletes=True,
    )

    # (Alerts/Reports) User whose credentials (RBAC, database OAuth2 tokens) are
    # used when rendering the content. When both the type and user are NULL,
    # the legacy ``ALERT_REPORTS_EXECUTORS`` resolution is used. Only honored when the
    # ``ALERT_REPORT_DYNAMIC_EXECUTOR`` feature flag is enabled.
    # The type survives user deletion, so a deleted fixed user cannot become
    # an unset legacy executor.
    run_as_type = Column(String(50), nullable=True)
    run_as_fk = Column(
        Integer, ForeignKey("ab_user.id", ondelete="SET NULL"), nullable=True
    )
    run_as = relationship("User", foreign_keys=[run_as_fk])

    # (Alerts) User whose credentials are used when running the alert condition
    # SQL query. NULL falls back to ``run_as`` and then to the legacy resolution.
    run_alert_query_as_type = Column(String(50), nullable=True)
    run_alert_query_as_fk = Column(
        Integer, ForeignKey("ab_user.id", ondelete="SET NULL"), nullable=True
    )
    run_alert_query_as = relationship("User", foreign_keys=[run_alert_query_as_fk])

    # (Alerts) Stamped last observations
    last_eval_dttm = Column(DateTime)
    last_state = Column(String(50), default=ReportState.NOOP)
    last_value = Column(Float)
    last_value_row_json = Column(MediumText())

    # (Alerts) Observed value validation related columns
    validator_type = Column(String(100))
    validator_config_json = Column(MediumText(), default="{}")

    # Log retention
    log_retention = Column(Integer, default=90)
    # (Alerts) After a success how long to wait for a new trigger (seconds)
    grace_period = Column(Integer, default=60 * 60 * 4)
    # (Alerts/Reports) Unlock a possible stalled working state
    working_timeout = Column(Integer, default=60 * 60 * 1)

    # (Reports) When generating a screenshot, bypass the cache?
    force_screenshot = Column(Boolean, default=False)

    custom_width = Column(Integer, nullable=True)
    custom_height = Column(Integer, nullable=True)

    # Retry configuration — user-configurable
    retry_on_failure = Column(
        Boolean, default=False, nullable=False, server_default="0"
    )
    retry_max_attempts = Column(Integer, default=3, nullable=False, server_default="3")
    send_failed_reports = Column(
        Boolean, default=False, nullable=False, server_default="0"
    )
    retry_notify_owners = Column(
        Boolean, default=True, nullable=False, server_default="1"
    )
    retry_notify_recipients = Column(
        Boolean, default=False, nullable=False, server_default="0"
    )

    # Retry state — written by the execution engine, not user-configurable
    retry_attempt = Column(Integer, default=0, nullable=False, server_default="0")
    retry_scheduled_dttm = Column(DateTime, nullable=True)
    execution_owner = Column(String(36), nullable=True)
    execution_window = Column(DateTime, nullable=True)

    extra: ReportScheduleExtra  # type: ignore

    email_subject = Column(String(255))

    # (Alerts/Reports) Include the call-to-action link back to Superset in
    # notifications? NULL is treated as True.
    include_cta = Column(Boolean, default=True, nullable=True)

    def __repr__(self) -> str:
        return str(self.name)

    @renders("crontab")
    def crontab_humanized(self) -> str:
        return get_cron_description(self.crontab)

    def get_native_filters_params(self) -> tuple[str, list[str]]:
        """
        Generate native filter params for dashboard URL.

        Returns:
            A tuple of (rison_encoded_params, list_of_warning_messages).
            Warnings are returned so they can be surfaced to users in the
            execution log.
        """
        params: dict[str, Any] = {}
        warnings: list[str] = []
        dashboard = self.extra.get("dashboard")
        if dashboard and dashboard.get("nativeFilters"):
            native_filters = dashboard.get("nativeFilters") or []
            for native_filter in native_filters:  # type: ignore
                native_filter_id = native_filter.get("nativeFilterId")
                filter_type = native_filter.get("filterType")

                if native_filter_id is None or filter_type is None:
                    warning_msg = (
                        f"Skipping malformed native filter missing required "
                        f"fields: {native_filter}"
                    )
                    warnings.append(warning_msg)
                    logger.warning(warning_msg)
                    continue

                filter_config, filter_warning = self._generate_native_filter(
                    native_filter_id,
                    filter_type,
                    native_filter.get("columnName") or "",
                    native_filter.get("filterValues") or [],
                )
                if filter_warning:
                    warnings.append(filter_warning)
                params = {**params, **filter_config}
            warnings.extend(self._missing_native_filter_warnings(native_filters))
        # The value is URL-encoded exactly once when the permalink redirect
        # builds the dashboard URL, so it must stay raw rison here.
        return rison.dumps(params), warnings

    def _live_native_filter_ids(self) -> set[str] | None:
        """
        Ids of the native filters configured on the live dashboard.

        ``None`` means the dashboard's filter configuration could not be read
        (no dashboard, malformed metadata), which callers treat as "cannot
        tell" rather than "nothing exists". Absent and ``null`` metadata read
        as an empty configuration instead, matching how save-time validation
        reads the same column: such a dashboard has no filters, so a stored
        filter id genuinely does not exist on it.

        Only string ids are collected. A configuration entry whose ``id`` is a
        list or dict can never equal a stored id, and gathering it into a set
        would raise ``TypeError`` before any comparison happened.
        """
        dashboard = getattr(self, "dashboard", None)
        if dashboard is None:
            return None
        metadata = json.loads_object(dashboard.json_metadata)
        if metadata is None:
            return None
        configuration = metadata.get("native_filter_configuration") or []
        if not isinstance(configuration, list):
            return None
        return {
            f["id"]
            for f in configuration
            if isinstance(f, dict) and isinstance(f.get("id"), str)
        }

    def _live_tab_ids(self) -> set[str] | None:
        """
        Ids present in the live dashboard's layout.

        ``None`` means the layout could not be read, with the same meaning as
        in :meth:`_live_native_filter_ids`.
        """
        dashboard = getattr(self, "dashboard", None)
        if dashboard is None:
            return None
        position = json.loads_object(dashboard.position_json)
        if position is None:
            return None
        return set(position.keys())

    @staticmethod
    def _referenced_tab_ids(dashboard_state: Mapping[str, Any]) -> set[str]:
        """
        Tab ids this report refers to, as delivery would actually apply them.

        Which ids matter depends on the branch ``get_dashboard_urls`` takes. An
        anchor holding a JSON list becomes one permalink per tab, each built by
        :meth:`BaseReportState._get_tabs_urls` with ``activeTabs`` set to
        ``None`` — so the stored ``activeTabs`` are dropped and a deleted id
        among them cannot change what is sent. Any other anchor goes through
        the single-permalink branch, which spreads the whole stored
        ``dashboard_state`` and so does apply ``activeTabs``.
        """
        anchor = dashboard_state.get("anchor")
        if anchor:
            try:
                anchor_list = json.loads(anchor)
            except (TypeError, ValueError):
                anchor_list = anchor
            if isinstance(anchor_list, list):
                return {tab for tab in anchor_list if isinstance(tab, str)}

        tab_ids: set[str] = set()
        active_tabs = dashboard_state.get("activeTabs")
        if isinstance(active_tabs, list):
            tab_ids.update(tab for tab in active_tabs if isinstance(tab, str))
        if isinstance(anchor, str) and anchor:
            # A single selected tab is stored as a bare id, not as JSON.
            tab_ids.add(anchor)
        return tab_ids

    def missing_dashboard_references(self, *, include_tabs: bool = True) -> list[str]:
        """
        Describe referenced dashboard objects that no longer exist.

        A report stores the native filter ids and tab anchors chosen when it
        was saved. Either can be deleted from the dashboard afterwards, which
        would otherwise leave the report delivering the unfiltered dashboard or
        its whole layout as if nothing were wrong. Metadata that cannot be read
        cannot confirm a stored filter either, so those ids count as missing
        too; an unreadable layout still yields no tab references, since a tab
        only decides which part of the layout is shown.

        ``include_tabs`` lets a caller leave the tab anchors out. Delivery
        ignores them while ``ALERT_REPORT_TABS`` is off, and refusing a report
        over an id that is never applied would only stop it being sent.
        """
        dashboard_state = self.extra.get("dashboard") or {}
        if not isinstance(dashboard_state, dict):
            return []
        missing: list[str] = []

        native_filters = dashboard_state.get("nativeFilters")
        live_filter_ids = self._live_native_filter_ids()
        if isinstance(native_filters, list) and getattr(self, "dashboard", None):
            # Metadata that can't be read can't confirm any stored filter, and
            # sending anyway would drop them all without a word.
            missing.extend(
                f"native filter {filter_id}"
                for native_filter in native_filters
                if isinstance(native_filter, dict)
                and (filter_id := native_filter.get("nativeFilterId")) is not None
                and (live_filter_ids is None or filter_id not in live_filter_ids)
            )

        if include_tabs and (live_tab_ids := self._live_tab_ids()) is not None:
            missing.extend(
                f"dashboard tab {tab_id}"
                for tab_id in sorted(self._referenced_tab_ids(dashboard_state))
                if tab_id not in live_tab_ids
            )

        return missing

    def _missing_native_filter_warnings(self, native_filters: Any) -> list[str]:
        """
        Warn about filters whose id no longer exists on the live dashboard.

        A filter deleted after the report was saved would otherwise be dropped
        from the rendered dashboard without any trace in the execution log.
        Anything that cannot be read (no dashboard, malformed metadata) yields
        no warnings rather than failing the run.
        """
        live_ids = self._live_native_filter_ids()
        if live_ids is None or not isinstance(native_filters, list):
            return []
        return [
            f"Native filter {native_filter_id} no longer exists on the dashboard; "
            "the report is sent without it"
            for native_filter in native_filters
            if isinstance(native_filter, dict)
            and (native_filter_id := native_filter.get("nativeFilterId")) is not None
            and native_filter_id not in live_ids
        ]

    def _generate_native_filter(
        self,
        native_filter_id: str,
        filter_type: str,
        column_name: str,
        values: list[Optional[str]],
    ) -> tuple[dict[str, Any], Optional[str]]:
        """
        Generate a native filter configuration for the given filter type.

        Returns:
            A tuple of (filter_config, warning_message). If the filter type is
            unrecognized, returns an empty dict and a warning message.
        """
        # Filter types that require at least one value
        requires_values = (
            "filter_time",
            "filter_timegrain",
            "filter_timecolumn",
            "filter_range",
        )
        if filter_type in requires_values and not values:
            warning_msg = (
                f"Skipping {filter_type} with empty filterValues "
                f"(filter_id: {native_filter_id})"
            )
            logger.warning(warning_msg)
            return {}, warning_msg

        if filter_type == "filter_time":
            return (
                {
                    native_filter_id or "": {
                        "id": native_filter_id or "",
                        "extraFormData": {"time_range": values[0]},
                        "filterState": {"value": values[0]},
                        "ownState": {},
                    }
                },
                None,
            )
        if filter_type == "filter_timegrain":
            return (
                {
                    native_filter_id or "": {
                        "id": native_filter_id or "",
                        "extraFormData": {
                            "time_grain_sqla": values[0],  # grain
                        },
                        "filterState": {
                            # "label": "30 second", # grain_label
                            "value": values  # grain
                        },
                        "ownState": {},
                    }
                },
                None,
            )

        if filter_type == "filter_timecolumn":
            return (
                {
                    native_filter_id or "": {
                        "extraFormData": {
                            "granularity_sqla": values[0]  # column_name
                        },
                        "filterState": {
                            "value": values  # column_name
                        },
                    }
                },
                None,
            )

        if filter_type == "filter_select":
            return (
                {
                    native_filter_id or "": {
                        "id": native_filter_id or "",
                        "extraFormData": {
                            "filters": [
                                {
                                    "col": column_name or "",
                                    "op": "IN",
                                    "val": values or [],
                                }
                            ]
                        },
                        "filterState": {
                            "label": column_name or "",
                            "validateStatus": False,
                            "value": values or [],
                        },
                        "ownState": {},
                    }
                },
                None,
            )
        if filter_type == "filter_range":
            # For range filters, values should be [min, max] or [value] for single value
            min_val = values[0] if len(values) > 0 else None
            max_val = values[1] if len(values) > 1 else None

            filters = []
            if min_val is not None:
                filters.append({"col": column_name or "", "op": ">=", "val": min_val})
            if max_val is not None:
                filters.append({"col": column_name or "", "op": "<=", "val": max_val})

            return (
                {
                    native_filter_id or "": {
                        "id": native_filter_id or "",
                        "extraFormData": {"filters": filters},
                        "filterState": {
                            "value": [min_val, max_val],
                            "label": f"{min_val} ≤ x ≤ {max_val}"
                            if min_val is not None and max_val is not None
                            else f"x ≥ {min_val}"
                            if min_val is not None
                            else f"x ≤ {max_val}"
                            if max_val is not None
                            else "",
                        },
                        "ownState": {},
                    }
                },
                None,
            )

        warning_msg = (
            f"Skipping native filter with unrecognized filter type '{filter_type}' "
            f"(filter_id: {native_filter_id})"
        )
        logger.warning(warning_msg)
        return {}, warning_msg


# What a run writes back to its schedule. Writing these is not an edit: the
# last modifier is shown in the list, gets failure emails and is preferred as
# the executor, so a run must not replace it with the executor or with nobody.
REPORT_RUN_STATE_COLUMNS = frozenset(
    {
        "last_eval_dttm",
        "last_state",
        "last_value",
        "last_value_row_json",
        "retry_attempt",
        "retry_scheduled_dttm",
        "execution_owner",
        "execution_window",
    }
)

# Add to the values of a bulk run-state UPDATE. A column named in the SET
# clause skips its ``onupdate``, so the audit columns keep their values.
KEEP_LAST_EDIT: dict[Any, Any] = {
    ReportSchedule.changed_on: ReportSchedule.changed_on,
    ReportSchedule.changed_by_fk: ReportSchedule.changed_by_fk,
}


@event.listens_for(ReportSchedule, "before_update")
def keep_last_edit_on_run_state_flush(
    mapper: Mapper, connection: Connection, target: ReportSchedule
) -> None:
    state = inspect(target)
    changed = {
        key
        for key in mapper.column_attrs.keys()
        if state.attrs[key].history.has_changes()
    }
    if changed and changed <= REPORT_RUN_STATE_COLUMNS:
        # SQL expressions, so this works whether or not the values are loaded.
        target.changed_on = ReportSchedule.changed_on
        target.changed_by_fk = ReportSchedule.changed_by_fk


class ReportRecipients(Model, AuditMixinNullable):
    """
    Report Recipients, meant to support multiple notification types, eg: Slack, email
    """

    __tablename__ = "report_recipient"
    id = Column(Integer, primary_key=True)
    type = Column(String(50), nullable=False)
    recipient_config_json = Column(MediumText(), default="{}")
    report_schedule_id = Column(
        Integer, ForeignKey("report_schedule.id"), nullable=False
    )
    report_schedule = relationship(
        ReportSchedule,
        backref=backref(
            "recipients",
            cascade="all,delete,delete-orphan",
            # SQLAlchemy 2.0 behavior: assigning `recipient.report_schedule`
            # no longer cascades the ReportRecipients into the
            # ReportSchedule's session; callers must add objects to a
            # session explicitly.
            cascade_backrefs=False,
        ),
        foreign_keys=[report_schedule_id],
    )

    __table_args__ = (
        Index("ix_report_recipient_report_schedule_id", report_schedule_id),
    )


class ReportExecutionLog(Model):  # pylint: disable=too-few-public-methods
    """
    Report Execution Log, hold the result of the report execution with timestamps,
    last observation and possible error messages
    """

    __tablename__ = "report_execution_log"
    id = Column(Integer, primary_key=True)
    uuid = Column(UUIDType(binary=True))

    # Timestamps
    scheduled_dttm = Column(DateTime, nullable=False)
    start_dttm = Column(DateTime)
    end_dttm = Column(DateTime)

    # (Alerts) Observed values
    value = Column(Float)
    value_row_json = Column(MediumText())

    state = Column(String(50), nullable=False)
    error_message = Column(Text)

    report_schedule_id = Column(
        Integer, ForeignKey("report_schedule.id"), nullable=False
    )
    report_schedule = relationship(
        ReportSchedule,
        backref=backref(
            "logs",
            cascade="all,delete,delete-orphan",
            # SQLAlchemy 2.0 behavior: assigning `log.report_schedule` no
            # longer cascades the ReportExecutionLog into the
            # ReportSchedule's session; callers must add objects to a
            # session explicitly.
            cascade_backrefs=False,
        ),
        foreign_keys=[report_schedule_id],
    )

    __table_args__ = (
        Index("ix_report_execution_log_report_schedule_id", report_schedule_id),
        Index("ix_report_execution_log_start_dttm", start_dttm),
    )
