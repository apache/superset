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
from functools import partial
from typing import Optional, TYPE_CHECKING

from sqlalchemy.exc import IntegrityError

from superset import db, is_feature_enabled, security_manager
from superset.commands.base import BaseCommand
from superset.commands.report.exceptions import (
    ReportScheduleDuplicateFailedError,
    ReportScheduleForbiddenError,
    ReportScheduleNotFoundError,
)
from superset.daos.report import ReportScheduleDAO
from superset.exceptions import SupersetSecurityException
from superset.reports.models import (
    ReportCreationMethod,
    ReportRecipients,
    ReportSchedule,
    ReportScheduleType,
    ReportState,
)
from superset.subjects.utils import get_user_subject, get_user_subject_ids
from superset.tasks.types import ExecutorType
from superset.utils.core import get_user, get_user_id
from superset.utils.decorators import on_error, transaction

if TYPE_CHECKING:
    from flask_appbuilder.security.sqla.models import User

    from superset.subjects.models import Subject

logger = logging.getLogger(__name__)

# ``ReportSchedule.name`` is ``String(150)``; keep the uniquified copy name
# inside the column length on strict databases.
MAX_NAME_LENGTH = 150
# Bound the uniquification loop so a pathological name space cannot spin.
MAX_NAME_ATTEMPTS = 1000


class DuplicateReportScheduleCommand(BaseCommand):
    """
    Duplicate an alert/report schedule.

    The copy carries the full schedule configuration (target, crontab,
    timezone, SQL/validator, recipients and editors) but none of the
    execution state, and it is always created inactive so duplicating a
    schedule can never immediately send a second copy of every
    notification. The user reviews and activates it explicitly.
    """

    def __init__(self, model_id: int):
        self._model_id = model_id

    @transaction(on_error=partial(on_error, reraise=ReportScheduleDuplicateFailedError))
    def run(self) -> ReportSchedule:
        original = self._load_model()
        for attempt in range(1, MAX_NAME_ATTEMPTS + 1):
            duplicate = self._build_duplicate(original, attempt)
            # Capture before flushing: a rollback expires the pending row.
            candidate_name = duplicate.name
            candidate_type = ReportScheduleType(duplicate.type)
            db.session.add(duplicate)
            try:
                db.session.flush()
            except IntegrityError:
                # Roll back before querying again: the failed flush leaves
                # the session unusable until it is rolled back.
                db.session.rollback()  # pylint: disable=consider-using-transaction
                if ReportScheduleDAO.validate_update_uniqueness(
                    candidate_name, candidate_type
                ):
                    # The picked name is still free, so this was not the
                    # (name, type) unique constraint -- for example a
                    # foreign key to a chart, dashboard, database or user
                    # deleted concurrently. Picking another name cannot
                    # fix it, so surface it instead of retrying every
                    # suffix. The transaction wrapper chains it into
                    # ReportScheduleDuplicateFailedError.
                    logger.exception(
                        "Duplicating report schedule %s failed with an "
                        "integrity error unrelated to its name",
                        self._model_id,
                    )
                    raise
                # A concurrent duplicate took the name we just picked (the
                # (name, type) unique constraint is the arbiter). Retry
                # with the next suffix. The rollback expires ``original``;
                # reload it before the next attempt reads its
                # configuration again.
                original = self._load_model()
                continue
            return duplicate
        raise ReportScheduleDuplicateFailedError()

    def validate(self) -> None:
        self._load_model()

    def _load_model(self) -> ReportSchedule:
        """Load the schedule and reject a missing row or a non-editor caller."""
        model = ReportScheduleDAO.find_by_id(self._model_id)
        if not model:
            raise ReportScheduleNotFoundError()
        try:
            security_manager.raise_for_editorship(model)
        except SupersetSecurityException as ex:
            raise ReportScheduleForbiddenError() from ex
        return model

    def _unique_name(self, original: ReportSchedule, attempt: int) -> str:
        """``"<name> (copy)"``, then ``"<name> (copy 2)"`` and so on."""
        suffix = " (copy)" if attempt == 1 else f" (copy {attempt})"
        base = original.name[: MAX_NAME_LENGTH - len(suffix)].rstrip()
        candidate = f"{base}{suffix}"
        # Skip names that already exist so the common path needs one flush;
        # the IntegrityError retry in ``run`` covers the race.
        while not ReportScheduleDAO.validate_update_uniqueness(
            candidate, ReportScheduleType(original.type)
        ):
            attempt += 1
            suffix = f" (copy {attempt})"
            base = original.name[: MAX_NAME_LENGTH - len(suffix)].rstrip()
            candidate = f"{base}{suffix}"
        return candidate

    def _executor_fields(
        self, original: ReportSchedule
    ) -> tuple[Optional[str], Optional[int], Optional[str], Optional[int]]:
        """
        Resolve the copy's ``run_as`` / ``run_alert_query_as`` fields.

        Mirrors create/update validation: only admins may point a schedule
        at another user (or at the legacy application default). An admin
        duplicate therefore preserves the executor configuration exactly.
        For a non-admin editor, an executor that would run as somebody
        else is reset to the duplicating user -- the same default create
        applies -- so duplicating can never mint a new schedule that
        executes with another user's credentials. Executor types that
        resolve relative to the schedule itself (creator/editor/...) are
        preserved: on the copy they resolve to the duplicating user, who
        is its creator and an editor. A query executor pointing at
        another user is cleared so it inherits the (reset) content
        executor. When the dynamic-executor feature is disabled the
        fields are not stored at all, exactly as create/update do.
        """
        if not is_feature_enabled("ALERT_REPORT_DYNAMIC_EXECUTOR"):
            return None, None, None, None
        if security_manager.is_admin():
            return (
                original.run_as_type,
                original.run_as_fk,
                original.run_alert_query_as_type,
                original.run_alert_query_as_fk,
            )

        current_user_id = get_user_id()
        run_as_type: Optional[str] = original.run_as_type
        run_as_fk = original.run_as_fk
        if run_as_type is None or (
            run_as_type == ExecutorType.FIXED_USER and run_as_fk != current_user_id
        ):
            # Legacy application default, a deleted fixed user, or another
            # user's credentials: none of these may be chosen by a
            # non-admin on create, so the copy runs as its creator.
            run_as_type = ExecutorType.FIXED_USER
            run_as_fk = current_user_id

        query_as_type: Optional[str] = original.run_alert_query_as_type
        query_as_fk = original.run_alert_query_as_fk
        if original.type == ReportScheduleType.REPORT or (
            query_as_type == ExecutorType.FIXED_USER and query_as_fk != current_user_id
        ):
            query_as_type = None
            query_as_fk = None
        return run_as_type, run_as_fk, query_as_type, query_as_fk

    def _editors(
        self, original: ReportSchedule, current_user: Optional["User"]
    ) -> list["Subject"]:
        """
        Editors for the copy: the original's, plus the duplicating user
        when no editor subject already covers them.

        An admin is deemed an editor of the original without holding an
        editor subject on it, so a verbatim copy would leave the
        duplicator -- the copy's creator and modifier -- outside its
        editors. The typed CREATOR_EDITOR / MODIFIER_EDITOR / EDITOR
        executors (EDITOR is the ``ALERT_REPORTS_EXECUTORS`` default)
        only resolve to a creator/modifier who is an editor subject of
        the schedule, so such a copy could never execute once activated.
        A duplicator already covered directly or through a role/group
        subject is not added again.
        """
        editors = list(original.editors)
        user_id = getattr(current_user, "id", None)
        if user_id and not (
            set(get_user_subject_ids(user_id)) & {editor.id for editor in editors}
        ):
            if subject := get_user_subject(user_id):
                editors.append(subject)
        return editors

    def _build_duplicate(
        self, original: ReportSchedule, attempt: int
    ) -> ReportSchedule:
        run_as_type, run_as_fk, query_as_type, query_as_fk = self._executor_fields(
            original
        )
        current_user = get_user()
        duplicate = ReportSchedule(
            type=original.type,
            name=self._unique_name(original, attempt),
            description=original.description,
            context_markdown=original.context_markdown,
            # Never start sending on duplicate: the copy is reviewed and
            # activated explicitly.
            active=False,
            crontab=original.crontab,
            # A copy is managed from Alerts & Reports even when the
            # original was a chart/dashboard subscription; keeping the
            # subscription creation method would break the
            # one-subscription-per-chart/dashboard invariant.
            creation_method=ReportCreationMethod.ALERTS_REPORTS,
            timezone=original.timezone,
            report_format=original.report_format,
            sql=original.sql,
            chart_id=original.chart_id,
            dashboard_id=original.dashboard_id,
            database_id=original.database_id,
            editors=self._editors(original, current_user),
            run_as_type=run_as_type,
            run_as_fk=run_as_fk,
            run_alert_query_as_type=query_as_type,
            run_alert_query_as_fk=query_as_fk,
            # Execution state starts fresh.
            last_eval_dttm=None,
            last_state=ReportState.NOOP,
            last_value=None,
            last_value_row_json=None,
            validator_type=original.validator_type,
            validator_config_json=original.validator_config_json,
            log_retention=original.log_retention,
            grace_period=original.grace_period,
            working_timeout=original.working_timeout,
            force_screenshot=original.force_screenshot,
            custom_width=original.custom_width,
            custom_height=original.custom_height,
            retry_on_failure=original.retry_on_failure,
            retry_max_attempts=original.retry_max_attempts,
            send_failed_reports=original.send_failed_reports,
            retry_notify_owners=original.retry_notify_owners,
            retry_notify_recipients=original.retry_notify_recipients,
            # Retry/execution-claim state starts fresh.
            retry_attempt=0,
            retry_scheduled_dttm=None,
            execution_owner=None,
            execution_window=None,
            # ``extra_json`` is an immutable JSON string, so copying it
            # verbatim cannot share mutable state with the original.
            extra_json=original.extra_json,
            email_subject=original.email_subject,
            include_cta=original.include_cta,
            created_by=current_user,
            changed_by=current_user,
        )
        # Recipients are new rows; their config JSON strings are copied
        # verbatim (email/Slack/webhook/Teams targets alike).
        duplicate.recipients = [
            ReportRecipients(
                type=recipient.type,
                recipient_config_json=recipient.recipient_config_json,
            )
            for recipient in original.recipients
        ]
        return duplicate
