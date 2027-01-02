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
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from typing import Any, TYPE_CHECKING

from flask_babel import gettext as _
from marshmallow import ValidationError
from sqlalchemy.exc import IntegrityError

from superset.commands.base import BaseCommand
from superset.commands.exceptions import DatasourceNotFoundValidationError
from superset.commands.security.exceptions import RLSDatasourceForbiddenError
from superset.commands.utils import populate_subject_list
from superset.connectors.sqla.models import SqlaTable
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
        # Name uniqueness is enforced by the database's unique constraint.
        # The violation surfaces at flush, after ``validate`` has run the
        # datasource access checks, so an unauthorized caller can't use
        # this error to learn whether a rule name is taken.
        raise ValidationError(
            {"name": [_("A rule with this name already exists.")]}
        ) from ex


class BaseRLSRuleCommand(BaseCommand, ABC):
    """Shared stateless validation for RLS rule create and update commands."""

    _properties: dict[str, Any]

    @staticmethod
    def _resolve_and_authorize_tables(table_ids: list[Any]) -> list[SqlaTable]:
        tables = (
            db.session.query(SqlaTable)
            .filter(SqlaTable.id.in_(table_ids))  # type: ignore[attr-defined,unused-ignore]
            .all()
        )
        if len(tables) != len(table_ids):
            raise DatasourceNotFoundValidationError()
        raise_for_datasource_access(tables)
        return tables

    @staticmethod
    def _resolve_subjects(
        properties: dict[str, Any],
        model: RowLevelSecurityFilter | None = None,
    ) -> list[Any]:
        if "subjects" in properties:
            subjects = (
                populate_subject_list(properties["subjects"], default_to_user=False)
                if properties["subjects"]
                else []
            )
            properties["subjects"] = subjects
            return subjects
        if model is not None:
            return list(model.subjects)
        return []

    @staticmethod
    def _validate_regular_subjects(
        properties: dict[str, Any],
        subjects: list[Any],
        model: RowLevelSecurityFilter | None = None,
    ) -> None:
        default_filter_type = model.filter_type if model is not None else None
        filter_type = properties.get("filter_type", default_filter_type)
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
        properties: dict[str, Any],
        model: RowLevelSecurityFilter | None = None,
    ) -> dict[str, Any]:
        """Validate and normalize a copy of the submitted RLS rule payload.

        ``properties`` is never mutated. Tables and subjects are resolved on
        the returned copy so ``validate()`` stays stateless.
        """
        resolved = dict(properties)
        # Datasource existence/access is validated before resolving subjects
        # and flushing, so an unauthorized caller is rejected before any
        # duplicate-name IntegrityError can surface.
        if model is None or "tables" in resolved:
            resolved["tables"] = self._resolve_and_authorize_tables(
                resolved.get("tables", [])
            )
        subjects = self._resolve_subjects(resolved, model=model)
        self._validate_regular_subjects(resolved, subjects, model=model)
        return resolved
