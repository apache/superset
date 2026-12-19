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
from superset.commands.security.utils import raise_for_datasource_access
from superset.commands.utils import populate_subject_list
from superset.connectors.sqla.models import SqlaTable
from superset.daos.security import RLSDAO
from superset.extensions import db
from superset.utils.core import RowLevelSecurityFilterType
from superset.utils.decorators import transaction

logger = logging.getLogger(__name__)


class CreateRLSRuleCommand(BaseCommand):
    def __init__(self, data: dict[str, Any]):
        self._properties = data.copy()

    @transaction()
    def run(self) -> Any:
        properties = self._validated_properties()
        try:
            new_model = RLSDAO.create(attributes=properties)
            db.session.flush()
        except IntegrityError as ex:
            # The preflight uniqueness check in ``validate`` isn't atomic with
            # this insert, so fall back to the database's unique constraint
            # and translate it into the same descriptive validation error.
            raise ValidationError(
                {"name": [_("A rule with this name already exists.")]}
            ) from ex
        return new_model

    def validate(self) -> None:
        self._validated_properties()

    def _validated_properties(self) -> dict[str, Any]:
        """
        Return the RLS rule attributes to persist.

        Tables and subjects are resolved on a copy. ``self._properties`` stays
        the submitted payload.
        """
        properties = dict(self._properties)
        table_ids = properties.get("tables", [])
        subject_ids = properties.get("subjects", [])

        # Datasource existence/access is validated before revealing whether
        # the requested name is already in use, so an unauthorized caller
        # can't use the duplicate-name response to enumerate rule names.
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
        if name and not RLSDAO.validate_uniqueness(name):
            raise ValidationError(
                {"name": [_("A rule with this name already exists.")]}
            )

        if (
            properties.get("filter_type") == RowLevelSecurityFilterType.REGULAR.value
            and not subject_ids
        ):
            raise ValidationError(
                {"subjects": ["Regular RLS filters require at least one subject."]}
            )

        if subject_ids:
            properties["subjects"] = populate_subject_list(
                subject_ids,
                default_to_user=False,
            )
        return properties
