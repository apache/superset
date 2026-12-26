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

from flask import current_app as app, session
from sqlalchemy.exc import OperationalError, SQLAlchemyError

from superset.commands.base import BaseCommand
from superset.commands.explore.form_data.parameters import CommandParameters
from superset.commands.explore.form_data.state import TemporaryExploreState
from superset.commands.explore.form_data.utils import check_access
from superset.commands.temporary_cache.exceptions import (
    TemporaryCacheCreateFailedError,
    TemporaryCacheDatabaseTimeoutError,
)
from superset.extensions import cache_manager, db
from superset.key_value.utils import random_key
from superset.temporary_cache.utils import cache_key
from superset.utils.core import DatasourceType, get_user_id
from superset.utils.schema import validate_json

logger = logging.getLogger(__name__)


class CreateFormDataCommand(BaseCommand):
    def __init__(self, cmd_params: CommandParameters):
        self._cmd_params = cmd_params

    def _get_session_id(self) -> str | None:
        """Get session ID. Can be overridden in subclasses."""
        return session.get("_id")

    def run(self) -> str:
        """
        Store the form data and return its key.

        Access-denied is raised, not returned as a missing key: callers
        that degrade gracefully on cache failures (for example the
        Explore redirect helper) must not silently swallow a permission
        failure, and the REST caller maps it to a 403.
        """
        self.validate()
        try:
            datasource_id = self._cmd_params.datasource_id
            datasource_type = self._cmd_params.datasource_type
            chart_id = self._cmd_params.chart_id
            tab_id = self._cmd_params.tab_id
            form_data = self._cmd_params.form_data
            check_access(
                datasource_id,
                chart_id,
                datasource_type,
                dashboard_id=self._cmd_params.dashboard_id,
            )
            contextual_key = cache_key(
                self._get_session_id(), tab_id, datasource_id, chart_id, datasource_type
            )
            key = cache_manager.explore_form_data_cache.get(contextual_key)
            if not key or not tab_id:
                key = random_key()
            if form_data:
                state: TemporaryExploreState = {
                    "owner": get_user_id(),
                    "datasource_id": datasource_id,
                    "datasource_type": DatasourceType(datasource_type),
                    "chart_id": chart_id,
                    "form_data": form_data,
                    "dashboard_id": self._cmd_params.dashboard_id,
                }
                state = self._prepare_state(state)
                timeout = app.config["EXPLORE_FORM_DATA_CACHE_CONFIG"].get(
                    "CACHE_DEFAULT_TIMEOUT"
                )
                if not cache_manager.explore_form_data_cache.set(
                    key, state, timeout=timeout
                ):
                    raise TemporaryCacheCreateFailedError()
                cache_manager.explore_form_data_cache.set(
                    contextual_key, key, timeout=timeout
                )
            return key
        except OperationalError as ex:
            # A statement timeout or connection-level failure while looking up
            # the chart/dataset (e.g. via check_access -> DAO.find_by_id) in
            # Superset's own metadata database. This is a transient
            # availability issue, not a Superset bug, so it must not log at
            # error/exception level or surface as the generic 500 used for
            # other create failures.
            logger.warning(
                "Database error while creating form_data cache entry: %s", ex
            )
            # Postgres leaves the transaction aborted after a timeout; roll
            # back so later writes (e.g. the event logger) can succeed.
            db.session.rollback()  # pylint: disable=consider-using-transaction
            raise TemporaryCacheDatabaseTimeoutError() from ex
        except SQLAlchemyError as ex:
            logger.exception("Error running create command")
            raise TemporaryCacheCreateFailedError() from ex

    def _prepare_state(self, state: TemporaryExploreState) -> TemporaryExploreState:
        """Allow server-side creators to attach envelope metadata before storage."""
        return state

    def validate(self) -> None:
        if self._cmd_params.form_data:
            validate_json(self._cmd_params.form_data)
