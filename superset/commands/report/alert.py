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
from operator import eq, ge, gt, le, lt, ne
from timeit import default_timer
from typing import Any
from uuid import UUID

import numpy as np
import pandas as pd
from celery.exceptions import SoftTimeLimitExceeded
from flask import current_app as app
from flask_babel import lazy_gettext as _

from superset import jinja_context, security_manager
from superset.commands.base import BaseCommand
from superset.commands.report.exceptions import (
    AlertQueryError,
    AlertQueryInvalidTypeError,
    AlertQueryMultipleColumnsError,
    AlertQueryMultipleRowsError,
    AlertQueryTimeout,
    AlertValidatorConfigError,
    ReportScheduleExecutorNotFoundError,
)
from superset.exceptions import SupersetSecurityException
from superset.reports.models import ReportSchedule, ReportScheduleValidatorType
from superset.reports.utils import get_dynamic_executor
from superset.sql.parse import SQLScript
from superset.tasks.exceptions import ExecutorNotFoundError
from superset.tasks.utils import get_executor
from superset.utils import json
from superset.utils.core import override_user
from superset.utils.decorators import logs_context
from superset.utils.retries import retry_call

logger = logging.getLogger(__name__)


ALERT_SQL_LIMIT = 2
# All sql statements have an applied LIMIT,
# to avoid heavy loads done by a user mistake

OPERATOR_FUNCTIONS = {">=": ge, ">": gt, "<=": le, "<": lt, "==": eq, "!=": ne}


def _is_null_value(value: Any) -> bool:
    """
    Whether an alert query result counts as NULL.

    ``pd.isna`` answers element-wise for list/array values -- how drivers
    return ARRAY columns -- so testing its result directly raises
    ``ValueError``. A container is a present value, never NULL, so only a
    scalar answer from ``pd.isna`` can mean NULL here.
    """
    if value is None:
        return True
    result = pd.isna(value)
    return bool(result) if isinstance(result, (bool, np.bool_)) else False


def _is_zero_value(value: Any) -> bool:
    """Whether an alert query result is the scalar zero.

    Comparing a container against ``0`` can likewise answer element-wise
    (ndarray) or with ``pd.NA``; neither is the scalar zero the NOT_NULL
    validator treats as "nothing to report".
    """
    result = value == 0
    return bool(result) if isinstance(result, (bool, np.bool_)) else False


class AlertCommand(BaseCommand):
    def __init__(self, report_schedule: ReportSchedule, execution_id: UUID):
        self._report_schedule = report_schedule
        self._execution_id = execution_id

    def run(self) -> tuple[bool, str | None]:
        """
        Executes an alert SQL query and validates it.
        Will set the report_schedule.last_value or last_value_row_json
        with the query result

        :return: tuple[bool, str | None] - (triggered, message)
            - triggered: True if alert condition was met
            - message: Optional info message explaining why alert didn't trigger
        :raises AlertQueryError: SQL query is not valid
        :raises AlertQueryInvalidTypeError: The output from the SQL query
        is not an allowed type
        :raises AlertQueryMultipleColumnsError: The SQL query returned multiple columns
        :raises AlertQueryMultipleRowsError: The SQL query returned multiple rows
        :raises AlertQueryTimeout: The SQL query received a celery soft timeout
        :raises AlertValidatorConfigError: The validator query data is not valid
        """
        result, info_message = self._evaluate_query()

        if self._is_validator_not_null:
            self._report_schedule.last_value_row_json = str(result)
            triggered = not _is_null_value(result) and not _is_zero_value(result)
            if not triggered:
                logger.debug(
                    "Alert not triggered for report_schedule_id=%s, "
                    "execution_id=%s, result=%s, message=%s",
                    self._report_schedule.id,
                    self._execution_id,
                    result,
                    info_message,
                )
            return (triggered, info_message)
        self._report_schedule.last_value = result
        try:
            config = json.loads(self._report_schedule.validator_config_json)
            operator = config["op"]
            threshold = config["threshold"]
            # Return False for None results to prevent false alert triggers
            if result is None:
                logger.debug(
                    "Alert not triggered (NULL result) for report_schedule_id=%s, "
                    "execution_id=%s, message=%s",
                    self._report_schedule.id,
                    self._execution_id,
                    info_message,
                )
                return (False, info_message)
            triggered = OPERATOR_FUNCTIONS[operator](result, threshold)
            return (triggered, None)
        except (KeyError, json.JSONDecodeError) as ex:
            raise AlertValidatorConfigError() from ex

    def _validate_not_null(
        self, rows: np.recarray[Any, Any]
    ) -> tuple[float | None, str | None]:
        self._validate_result(rows)
        value = rows[0][1]
        # Normalize NULL/NaN to None for consistency with _validate_operator
        if _is_null_value(value):
            return None, "Query returned NULL value"
        return value, None

    @staticmethod
    def _validate_result(rows: np.recarray[Any, Any]) -> None:
        # check if query return more than one row
        if len(rows) > 1:
            raise AlertQueryMultipleRowsError(
                message=_(
                    "Alert query returned more than one row. %(num_rows)s rows returned",  # noqa: E501
                    num_rows=len(rows),
                )
            )
        # check if query returned more than one column
        if len(rows[0]) > 2:
            raise AlertQueryMultipleColumnsError(
                # len is subtracted by 1 to discard pandas index column
                _(
                    "Alert query returned more than one column. "
                    "%(num_cols)s columns returned",
                    num_cols=(len(rows[0]) - 1),
                )
            )

    def _validate_operator(
        self, rows: np.recarray[Any, Any]
    ) -> tuple[float | None, str | None]:
        self._validate_result(rows)

        value = rows[0][1]
        if _is_null_value(value):
            return None, "Query returned NULL value"

        if _is_zero_value(value):
            return 0.0, None
        if isinstance(value, (list, tuple, set, dict, np.ndarray)):
            # A container has no numeric reading; float() would either raise
            # or, for a one-element array, quietly unwrap it.
            raise AlertQueryInvalidTypeError()
        try:
            return float(value), None
        except (AssertionError, TypeError, ValueError) as ex:
            raise AlertQueryInvalidTypeError() from ex

    @property
    def _is_validator_not_null(self) -> bool:
        return (
            self._report_schedule.validator_type == ReportScheduleValidatorType.NOT_NULL
        )

    @property
    def _is_validator_operator(self) -> bool:
        return (
            self._report_schedule.validator_type == ReportScheduleValidatorType.OPERATOR
        )

    def _get_alert_metadata_from_object(self) -> dict[str, Any]:
        return {
            "report_schedule_id": self._report_schedule.id,
            "execution_id": self._execution_id,
        }

    def _validate_rendered_sql(self, rendered_sql: str) -> None:
        """
        Enforce SQL-level constraints on the rendered alert query: a single
        statement, no client-side file transfer, and no mutations unless the
        database allows DML.
        """
        database = self._report_schedule.database
        script = SQLScript(rendered_sql, engine=database.backend)
        if len(script.statements) != 1:
            raise AlertQueryError(message=_("Alert query must be a single statement"))
        # Rejected regardless of `allow_dml`: these do host file I/O, not DML.
        if commands := script.get_client_file_transfer_commands():
            raise AlertQueryError(
                message=_(
                    "Alert query must not contain the file-transfer "
                    "command(s): %(commands)s",
                    commands=", ".join(commands),
                )
            )
        if script.has_mutation() and not database.allow_dml:
            raise AlertQueryError(message=_("Alert query must be read-only"))

    @logs_context(context_func=_get_alert_metadata_from_object)
    def _execute_query(self) -> pd.DataFrame:
        """
        Executes the actual alert SQL query template

        :return: A pandas dataframe
        :raises AlertQueryError: SQL query is not valid
        :raises AlertQueryTimeout: The SQL query received a celery soft timeout
        """
        try:
            user = get_dynamic_executor(self._report_schedule, alert_query=True)
            if user is not None:
                username = user.username
            else:
                executor, username = get_executor(  # pylint: disable=unused-variable
                    executors=app.config["ALERT_REPORTS_EXECUTORS"],
                    model=self._report_schedule,
                )
                user = security_manager.find_user(username)
            # A deleted/disabled executor user makes find_user return None. Raise
            # the dedicated error so the handler below re-surfaces it instead of
            # masking it as an opaque AlertQueryError (or letting the missing user
            # surface as a NoneType error from the downstream auth flow).
            if user is None or not user.is_active:
                raise ReportScheduleExecutorNotFoundError(username)

            with override_user(user):
                sql_template = jinja_context.get_template_processor(
                    self._report_schedule.database
                )
                rendered_sql = sql_template.process_template(self._report_schedule.sql)
                self._validate_rendered_sql(rendered_sql)
                limited_rendered_sql = (
                    self._report_schedule.database.apply_limit_to_sql(
                        rendered_sql, ALERT_SQL_LIMIT
                    )
                )

                if app.config["MUTATE_ALERT_QUERY"]:
                    limited_rendered_sql = (
                        self._report_schedule.database.mutate_sql_based_on_config(
                            limited_rendered_sql
                        )
                    )
                # Run table-level authorization as the executing user against
                # the rendered SQL.
                try:
                    security_manager.raise_for_access(
                        database=self._report_schedule.database,
                        sql=rendered_sql,
                        force_dataset_match=True,
                    )
                except SupersetSecurityException as ex:
                    raise AlertQueryError(
                        message=_("Alert query failed the authorization check")
                    ) from ex
                start = default_timer()
                df = self._report_schedule.database.get_df(sql=limited_rendered_sql)
                stop = default_timer()
                logger.info(
                    "Query for %s took %.2f ms",
                    self._execution_id,
                    (stop - start) * 1000.0,
                )
                return df
        except SoftTimeLimitExceeded as ex:
            logger.warning("A timeout occurred while executing the alert query: %s", ex)
            raise AlertQueryTimeout() from ex
        except ExecutorNotFoundError as ex:
            raise ReportScheduleExecutorNotFoundError() from ex
        except ReportScheduleExecutorNotFoundError:
            # A missing executor user is a configuration problem, not a transient
            # query error; surface the typed error rather than masking it.
            raise
        except AlertQueryError:
            # Re-raise the typed validation/authorization errors as-is instead
            # of masking them behind the generic error below.
            raise
        except Exception as ex:
            logger.warning("An error occurred when running alert query")
            # The exception message here can reveal to much information to malicious
            # users, so we raise a generic message.
            raise AlertQueryError(
                message=_("An error occurred when running alert query")
            ) from ex

    def validate(self) -> None:
        """Validate the query result as a Pandas DataFrame."""
        self._evaluate_query()

    def _evaluate_query(self) -> tuple[float | None, str | None]:
        """
        Run the alert query and return its scalar result and an optional note.

        The note explains a result that does not trigger (NULL or an empty
        set). Nothing is stored on the command.
        """
        # When there are transient errors when executing queries, users will get
        # notified with the error stacktrace which can be avoided by retrying
        df = retry_call(
            self._execute_query,
            exception=AlertQueryError,
            max_tries=app.config["ALERT_REPORTS_QUERY_EXECUTION_MAX_TRIES"],
        )

        if df.empty and self._is_validator_not_null:
            return None, None
        if df.empty and self._is_validator_operator:
            logger.debug(
                "Alert query returned empty result for report_schedule_id=%s, "
                "execution_id=%s.",
                self._report_schedule.id,
                self._execution_id,
            )
            return None, "Query returned no rows (empty result set)"
        rows = df.to_records()
        if self._is_validator_not_null:
            return self._validate_not_null(rows)
        return self._validate_operator(rows)
