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
"""``validate()`` must not leave command state changed.

SIP-99C: ``run()`` consumes what validation returns. A later ``validate()``
must not be required for that data to exist on the command.
"""

from __future__ import annotations

import copy
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from marshmallow import ValidationError

from superset.commands.security.create import CreateRLSRuleCommand
from superset.commands.security.delete import DeleteRLSRuleCommand
from superset.commands.security.exceptions import RLSRuleNotFoundError
from superset.commands.security.update import UpdateRLSRuleCommand
from superset.utils.core import RowLevelSecurityFilterType


def _assert_unchanged(command: Any) -> None:
    before = copy.deepcopy(command.__dict__)
    command.validate()
    assert command.__dict__ == before


def _mock_tables(*table_ids: int) -> list[MagicMock]:
    tables = []
    for table_id in table_ids:
        table = MagicMock()
        table.id = table_id
        tables.append(table)
    return tables


def _patch_query(module: str, tables: list[MagicMock]):
    query = MagicMock()
    query.filter.return_value.all.return_value = tables
    return patch(f"{module}.db.session.query", return_value=query)


def test_create_rls_rule_validate_does_not_mutate_state() -> None:
    tables = _mock_tables(1)
    submitted = {"name": "rule", "tables": [1], "subjects": []}
    command = CreateRLSRuleCommand(submitted)

    with (
        _patch_query("superset.commands.security.create", tables),
        patch(
            "superset.commands.security.create.RLSDAO.validate_uniqueness",
            return_value=True,
        ),
        patch(
            "superset.commands.security.utils.security_manager.can_access_datasource",
            return_value=True,
        ),
    ):
        _assert_unchanged(command)
        properties = command._validated_properties()  # noqa: SLF001

    assert command._properties == submitted  # noqa: SLF001
    assert properties["tables"] == tables
    assert submitted["tables"] == [1]


def test_create_rls_rule_validate_restores_state_when_name_is_taken() -> None:
    tables = _mock_tables(1)
    command = CreateRLSRuleCommand({"name": "dup", "tables": [1], "subjects": []})
    before = copy.deepcopy(command.__dict__)

    with (
        _patch_query("superset.commands.security.create", tables),
        patch(
            "superset.commands.security.create.RLSDAO.validate_uniqueness",
            return_value=False,
        ),
        patch(
            "superset.commands.security.utils.security_manager.can_access_datasource",
            return_value=True,
        ),
        pytest.raises(ValidationError),
    ):
        command.validate()

    assert command.__dict__ == before


def test_update_rls_rule_validate_does_not_mutate_state() -> None:
    tables = _mock_tables(1)
    rule = MagicMock()
    rule.id = 1
    rule.filter_type = RowLevelSecurityFilterType.BASE.value
    rule.subjects = []
    submitted = {"name": "renamed", "tables": [1], "subjects": []}
    command = UpdateRLSRuleCommand(1, submitted)

    with (
        _patch_query("superset.commands.security.update", tables),
        patch(
            "superset.commands.security.update.RLSDAO.find_by_id",
            return_value=rule,
        ),
        patch(
            "superset.commands.security.update.RLSDAO.get_tables",
            return_value=tables,
        ),
        patch(
            "superset.commands.security.update.RLSDAO.validate_uniqueness",
            return_value=True,
        ),
        patch(
            "superset.commands.security.utils.security_manager.can_access_datasource",
            return_value=True,
        ),
    ):
        _assert_unchanged(command)
        model, properties = command._validated_model_and_properties()  # noqa: SLF001

    assert model is rule
    assert command._properties == submitted  # noqa: SLF001
    assert properties["tables"] == tables
    assert submitted["tables"] == [1]


def test_update_rls_rule_validate_restores_state_when_rule_is_missing() -> None:
    command = UpdateRLSRuleCommand(1, {"name": "renamed"})
    before = copy.deepcopy(command.__dict__)

    with (
        patch(
            "superset.commands.security.update.RLSDAO.find_by_id",
            return_value=None,
        ),
        pytest.raises(RLSRuleNotFoundError),
    ):
        command.validate()

    assert command.__dict__ == before


def test_delete_rls_rule_validate_does_not_mutate_state() -> None:
    tables = _mock_tables(1)
    command = DeleteRLSRuleCommand([1])

    with (
        patch(
            "superset.commands.security.delete.RLSDAO.find_by_ids",
            return_value=[MagicMock()],
        ),
        patch(
            "superset.commands.security.delete.RLSDAO.find_tables",
            return_value=tables,
        ),
        patch(
            "superset.commands.security.utils.security_manager.can_access_datasource",
            return_value=True,
        ),
    ):
        _assert_unchanged(command)


def test_delete_rls_rule_validate_restores_state_when_rule_is_missing() -> None:
    command = DeleteRLSRuleCommand([1])
    before = copy.deepcopy(command.__dict__)

    with (
        patch(
            "superset.commands.security.delete.RLSDAO.find_by_ids",
            return_value=[],
        ),
        pytest.raises(RLSRuleNotFoundError),
    ):
        command.validate()

    assert command.__dict__ == before
