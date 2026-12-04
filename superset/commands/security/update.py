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
from typing import Any, Optional

from flask_babel import gettext as _
from marshmallow import ValidationError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm.attributes import set_committed_value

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
        self._tables = self._properties.get("tables", [])
        self._subjects = self._properties.get("subjects", [])
        self._model: Optional[RowLevelSecurityFilter] = None

    @transaction()
    def run(self) -> Any:
        self.validate()
        assert self._model
        try:
            updated_model = RLSDAO.update(self._model, self._properties)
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
        self._model = RLSDAO.find_by_id(int(self._model_id))
        if not self._model:
            raise RLSRuleNotFoundError()

        # Datasource access is validated before revealing whether the
        # requested name is already in use, so an unauthorized caller can't
        # use the duplicate-name response to enumerate rule names.
        # Any update mutates the rule, including one that rebinds it to other
        # tables, which lifts the filter from the tables it leaves. The caller
        # must therefore access the rule's current tables, archived ones
        # included, and the new ones when ``tables`` is present.
        current_tables = RLSDAO.get_tables(self._model)
        raise_for_datasource_access(current_tables)
        if "tables" in self._properties:
            tables = (
                db.session.query(SqlaTable)
                .filter(SqlaTable.id.in_(self._tables))  # type: ignore[attr-defined]
                .all()
            )
            if len(tables) != len(self._tables):
                raise DatasourceNotFoundValidationError()
            raise_for_datasource_access(tables)
            visible_tables = (
                db.session.query(SqlaTable)
                .filter(SqlaTable.id.in_([table.id for table in current_tables]))
                .all()
            )
            visible_ids = {table.id for table in visible_tables}
            # The edit form only receives visible datasets. Preserve hidden
            # bindings so saving its selection cannot silently remove them.
            self._properties["tables"] = tables + [
                table for table in current_tables if table.id not in visible_ids
            ]
            # Compare replacements with every stored binding, not just visible ones.
            set_committed_value(self._model, "tables", current_tables)

        name = self._properties.get("name")
        if name and not RLSDAO.validate_uniqueness(name, self._model.id):
            raise ValidationError(
                {"name": [_("A rule with this name already exists.")]}
            )

        # Only resolve and overwrite the relationships that are actually present
        # in the request body. A partial update (e.g. changing only the name)
        # must leave the rule's existing tables/subjects bindings untouched
        # rather than replacing them with empty lists.
        if "subjects" in self._properties:
            subjects = populate_subject_list(
                self._subjects,
                default_to_user=False,
            )
            self._properties["subjects"] = subjects
        else:
            subjects = list(self._model.subjects)

        filter_type = self._properties.get("filter_type", self._model.filter_type)
        filter_type_value = getattr(filter_type, "value", filter_type)
        if (
            filter_type_value == RowLevelSecurityFilterType.REGULAR.value
            and not subjects
        ):
            raise ValidationError(
                {"subjects": ["Regular RLS filters require at least one subject."]}
            )
