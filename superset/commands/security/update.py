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
from typing import Any

from flask_babel import gettext as _
from marshmallow import ValidationError
from sqlalchemy.exc import IntegrityError

from superset.commands.base import BaseCommand
from superset.commands.exceptions import DatasourceNotFoundValidationError
from superset.commands.security.exceptions import RLSRuleNotFoundError
from superset.commands.security.utils import raise_for_datasource_access
from superset.commands.utils import populate_subject_list
from superset.connectors.sqla.models import RowLevelSecurityFilter, SqlaTable
from superset.daos.security import RLSDAO
from superset.extensions import db
from superset.utils.core import RowLevelSecurityFilterType
from superset.utils.decorators import transaction

logger = logging.getLogger(__name__)


class UpdateRLSRuleCommand(BaseCommand):
    def __init__(self, model_id: int, data: dict[str, Any]):
        self._model_id = model_id
        self._properties = data.copy()

    @transaction()
    def run(self) -> Any:
        model, properties = self._validated_model_and_properties()
        try:
            updated_model = RLSDAO.update(model, properties)
            db.session.flush()
        except IntegrityError as ex:
            # The preflight uniqueness check in ``validate`` isn't atomic with
            # this update, so fall back to the database's unique constraint
            # and translate it into the same descriptive validation error.
            raise ValidationError(
                {"name": [_("A rule with this name already exists.")]}
            ) from ex
        return updated_model

    def validate(self) -> None:
        self._validated_model_and_properties()

    def _validated_model_and_properties(
        self,
    ) -> tuple[RowLevelSecurityFilter, dict[str, Any]]:
        """
        Load the rule and normalize a copy of the submitted payload.

        Tables and subjects are resolved on the copy. ``self._properties``
        stays the submitted payload.
        """
        model = RLSDAO.find_by_id(int(self._model_id))
        if not model:
            raise RLSRuleNotFoundError()

        properties = dict(self._properties)

        # Datasource access is validated before revealing whether the
        # requested name is already in use, so an unauthorized caller can't
        # use the duplicate-name response to enumerate rule names.
        # Any update mutates the rule, including one that rebinds it to other
        # tables, which lifts the filter from the tables it leaves. The caller
        # must therefore access the rule's current tables, archived ones
        # included, and the new ones when ``tables`` is present.
        current_tables = RLSDAO.get_tables(model)
        raise_for_datasource_access(current_tables)
        if "tables" in properties:
            table_ids = properties["tables"]
            tables = (
                db.session.query(SqlaTable)
                .filter(SqlaTable.id.in_(table_ids))  # type: ignore[attr-defined]
                .all()
            )
            if len(tables) != len(table_ids):
                raise DatasourceNotFoundValidationError()
            raise_for_datasource_access(tables)
            properties["tables"] = tables

        name = properties.get("name")
        if name and not RLSDAO.validate_uniqueness(name, model.id):
            raise ValidationError(
                {"name": [_("A rule with this name already exists.")]}
            )

        # Only resolve and overwrite the relationships that are actually present
        # in the request body. A partial update (e.g. changing only the name)
        # must leave the rule's existing tables/subjects bindings untouched
        # rather than replacing them with empty lists.
        if "subjects" in properties:
            subjects = populate_subject_list(
                properties["subjects"],
                default_to_user=False,
            )
            properties["subjects"] = subjects
        else:
            subjects = list(model.subjects)

        filter_type = properties.get("filter_type", model.filter_type)
        filter_type_value = getattr(filter_type, "value", filter_type)
        if (
            filter_type_value == RowLevelSecurityFilterType.REGULAR.value
            and not subjects
        ):
            raise ValidationError(
                {"subjects": ["Regular RLS filters require at least one subject."]}
            )
        return model, properties
