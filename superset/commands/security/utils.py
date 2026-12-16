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

from abc import ABC
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from typing import Any, Optional, TYPE_CHECKING

from flask_babel import gettext as _
from marshmallow import ValidationError
from sqlalchemy.exc import IntegrityError

from superset.commands.base import BaseCommand
from superset.commands.exceptions import DatasourceNotFoundValidationError
from superset.commands.security.exceptions import RLSDatasourceForbiddenError
from superset.commands.utils import populate_subject_list
from superset.connectors.sqla.models import SqlaTable
from superset.daos.security import RLSDAO
from superset.extensions import db, security_manager
from superset.utils.core import RowLevelSecurityFilterType

if TYPE_CHECKING:
    from superset.connectors.sqla.models import RowLevelSecurityFilter


def raise_for_datasource_access(tables: Iterable[SqlaTable]) -> None:
    """Enforce datasource access for every table referenced by an RLS rule.

    A caller may only create, update, or delete an RLS rule if they can access
    every datasource it references. This mirrors the standard datasource access
    checks applied elsewhere and is shared by the RLS rule commands to keep the
    enforcement consistent.

    :raises RLSDatasourceForbiddenError: if the caller cannot access one or more
        of the referenced datasources.
    """
    for table in tables:
        if not security_manager.can_access_datasource(datasource=table):
            raise RLSDatasourceForbiddenError()


@contextmanager
def handle_rls_name_integrity_error() -> Iterator[None]:
    """Translate a unique-constraint IntegrityError into a name ValidationError."""
    try:
        yield
    except IntegrityError as ex:
        # The preflight uniqueness check in ``validate`` isn't atomic with
        # this write, so fall back to the database's unique constraint
        # and translate it into the same descriptive validation error.
        raise ValidationError(
            {"name": [_("A rule with this name already exists.")]}
        ) from ex


class BaseRLSRuleCommand(BaseCommand, ABC):
    """Shared validation for RLS rule create and update commands."""

    _properties: dict[str, Any]
    _tables: list[Any]
    _subjects: list[Any]
    _model: Optional[RowLevelSecurityFilter] = None

    def _resolve_and_authorize_tables(self) -> None:
        tables = (
            db.session.query(SqlaTable)
            .filter(SqlaTable.id.in_(self._tables))  # type: ignore[attr-defined,unused-ignore]
            .all()
        )
        if len(tables) != len(self._tables):
            raise DatasourceNotFoundValidationError()
        raise_for_datasource_access(tables)
        self._properties["tables"] = tables

    def _validate_name_uniqueness(self, rule_id: Optional[int] = None) -> None:
        name = self._properties.get("name")
        if not name:
            return
        is_unique = (
            RLSDAO.validate_uniqueness(name)
            if rule_id is None
            else RLSDAO.validate_uniqueness(name, rule_id)
        )
        if not is_unique:
            raise ValidationError(
                {"name": [_("A rule with this name already exists.")]}
            )

    def _resolve_subjects(
        self,
        populate_fn: Callable[..., list[Any]] = populate_subject_list,
    ) -> list[Any]:
        if "subjects" in self._properties:
            subjects = (
                populate_fn(self._subjects, default_to_user=False)
                if self._subjects
                else []
            )
            self._properties["subjects"] = subjects
            return subjects
        if self._model is not None:
            return list(self._model.subjects)
        return []

    def _validate_regular_subjects(self, subjects: list[Any]) -> None:
        default_filter_type = (
            self._model.filter_type if self._model is not None else None
        )
        filter_type = self._properties.get("filter_type", default_filter_type)
        filter_type_value = getattr(filter_type, "value", filter_type)
        if (
            filter_type_value == RowLevelSecurityFilterType.REGULAR.value
            and not subjects
        ):
            raise ValidationError(
                {"subjects": ["Regular RLS filters require at least one subject."]}
            )

    def _validate_rls_rule(
        self,
        *,
        rule_id: Optional[int] = None,
        populate_fn: Callable[..., list[Any]] = populate_subject_list,
    ) -> None:
        # Datasource existence/access is validated before revealing whether
        # the requested name is already in use, so an unauthorized caller
        # can't use the duplicate-name response to enumerate rule names.
        if self._model is None or "tables" in self._properties:
            self._resolve_and_authorize_tables()
        self._validate_name_uniqueness(rule_id=rule_id)
        subjects = self._resolve_subjects(populate_fn=populate_fn)
        self._validate_regular_subjects(subjects)
