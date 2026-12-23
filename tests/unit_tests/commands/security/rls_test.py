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
from collections.abc import Iterator
from unittest.mock import MagicMock, patch

import pytest
from marshmallow import ValidationError
from sqlalchemy.exc import IntegrityError

from superset.commands.security.create import CreateRLSRuleCommand
from superset.commands.security.delete import DeleteRLSRuleCommand
from superset.commands.security.exceptions import RLSDatasourceForbiddenError
from superset.commands.security.update import UpdateRLSRuleCommand
from superset.utils.core import RowLevelSecurityFilterType


@pytest.fixture(autouse=True)
def _rule_tables_from_mock() -> Iterator[None]:
    """Serve a mocked rule's bindings from its ``tables`` attribute.

    The lookup that includes archived datasets runs against a real ORM in
    ``rls_archived_tables_test.py``.
    """
    with patch(
        "superset.daos.security.RLSDAO.get_tables",
        side_effect=lambda rule: rule.tables,
    ):
        yield


def _mock_tables(*table_ids: int) -> list[MagicMock]:
    tables = []
    for table_id in table_ids:
        table = MagicMock()
        table.id = table_id
        tables.append(table)
    return tables


def _patch_query(module: str, tables: list[MagicMock]):
    """Patch db.session.query(...).filter(...).all() to return ``tables``."""
    query = MagicMock()
    query.filter.return_value.all.return_value = tables
    return patch(f"{module}.db.session.query", return_value=query)


def test_create_rls_rule_forbidden_when_no_datasource_access() -> None:
    tables = _mock_tables(1)

    with (
        _patch_query("superset.commands.security.create", tables),
        patch(
            "superset.commands.security.utils.security_manager.can_access_datasource",
            return_value=False,
        ) as can_access,
    ):
        command = CreateRLSRuleCommand({"tables": [1], "subjects": []})
        with pytest.raises(RLSDatasourceForbiddenError):
            command.validate()

    can_access.assert_called_once_with(datasource=tables[0])


def test_create_rls_rule_allowed_when_datasource_access() -> None:
    tables = _mock_tables(1, 2)

    with (
        _patch_query("superset.commands.security.create", tables),
        patch(
            "superset.commands.security.utils.security_manager.can_access_datasource",
            return_value=True,
        ) as can_access,
    ):
        command = CreateRLSRuleCommand({"tables": [1, 2], "subjects": []})
        properties = command._validated_properties()  # noqa: SLF001

    # Access is checked for every referenced datasource.
    assert can_access.call_count == 2
    assert properties["tables"] == tables
    assert command._properties["tables"] == [1, 2]  # noqa: SLF001


def test_create_rls_rule_forbidden_if_any_datasource_denied() -> None:
    tables = _mock_tables(1, 2)

    with (
        _patch_query("superset.commands.security.create", tables),
        patch(
            "superset.commands.security.utils.security_manager.can_access_datasource",
            side_effect=[True, False],
        ),
    ):
        command = CreateRLSRuleCommand({"tables": [1, 2], "subjects": []})
        with pytest.raises(RLSDatasourceForbiddenError):
            command.validate()


def test_create_regular_rls_rule_requires_subjects() -> None:
    tables = _mock_tables(1)

    with (
        _patch_query("superset.commands.security.create", tables),
        patch(
            "superset.commands.security.utils.security_manager.can_access_datasource",
            return_value=True,
        ),
    ):
        command = CreateRLSRuleCommand(
            {
                "filter_type": RowLevelSecurityFilterType.REGULAR.value,
                "tables": [1],
                "subjects": [],
            }
        )

        with pytest.raises(ValidationError) as exc:
            command.validate()

    assert "subjects" in exc.value.messages


def test_create_rls_rule_rejects_duplicate_name() -> None:
    tables = _mock_tables(1)

    with (
        _patch_query("superset.commands.security.create", tables),
        patch(
            "superset.commands.security.utils.security_manager.can_access_datasource",
            return_value=True,
        ),
        patch(
            "superset.commands.security.create.RLSDAO.validate_uniqueness",
            return_value=False,
        ) as validate_uniqueness,
    ):
        command = CreateRLSRuleCommand({"name": "dup", "tables": [1], "subjects": []})
        with pytest.raises(ValidationError) as exc:
            command.validate()

    validate_uniqueness.assert_called_once_with("dup")
    assert "name" in exc.value.messages


def test_create_rls_rule_allows_unique_name() -> None:
    tables = _mock_tables(1)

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
        command = CreateRLSRuleCommand(
            {"name": "unique", "tables": [1], "subjects": []}
        )
        command.validate()


def test_create_rls_rule_translates_concurrent_duplicate_name() -> None:
    """A unique-constraint violation surfaced at flush time (e.g. from a
    concurrent request that slipped past the preflight check) must be
    translated into the same descriptive validation error, not left as an
    opaque database error.
    """
    command = CreateRLSRuleCommand({"name": "dup", "tables": [1], "subjects": []})

    with (
        patch.object(
            command,
            "_validated_properties",
            return_value=command._properties,  # noqa: SLF001
        ),
        patch("superset.commands.security.create.RLSDAO.create"),
        patch(
            "superset.commands.security.create.db.session.flush",
            side_effect=IntegrityError("stmt", {}, Exception("duplicate name")),
        ),
    ):
        with pytest.raises(ValidationError) as exc:
            command.run.__wrapped__(command)

    assert "name" in exc.value.messages


def test_create_rls_rule_run_passes_resolved_tables_and_subjects() -> None:
    """``run()`` persists the resolved tables and subjects, not the submitted IDs."""
    tables = _mock_tables(1)
    subjects = [MagicMock()]
    command = CreateRLSRuleCommand({"name": "rule", "tables": [1], "subjects": [2]})
    created = MagicMock()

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
        patch(
            "superset.commands.security.create.populate_subject_list",
            return_value=subjects,
        ),
        patch(
            "superset.commands.security.create.RLSDAO.create",
            return_value=created,
        ) as create,
        patch("superset.commands.security.create.db.session.flush"),
    ):
        assert command.run.__wrapped__(command) is created

    create.assert_called_once()
    attributes = create.call_args.kwargs["attributes"]
    assert attributes["tables"] == tables
    assert attributes["subjects"] == subjects
    assert command._properties["tables"] == [1]  # noqa: SLF001
    assert command._properties["subjects"] == [2]  # noqa: SLF001


def test_update_rls_rule_translates_concurrent_duplicate_name() -> None:
    """Same as the create-command race, but for the update path."""
    command = UpdateRLSRuleCommand(1, {"name": "dup"})
    rule = MagicMock()

    with (
        patch.object(
            command,
            "_validated_model_and_properties",
            return_value=(rule, command._properties),  # noqa: SLF001
        ),
        patch("superset.commands.security.update.RLSDAO.update"),
        patch(
            "superset.commands.security.update.db.session.flush",
            side_effect=IntegrityError("stmt", {}, Exception("duplicate name")),
        ),
    ):
        with pytest.raises(ValidationError) as exc:
            command.run.__wrapped__(command)

    assert "name" in exc.value.messages


def test_update_rls_rule_run_passes_resolved_tables_and_subjects() -> None:
    """``run()`` persists the resolved tables and subjects, not the submitted IDs."""
    tables = _mock_tables(1)
    subjects = [MagicMock()]
    rule = MagicMock()
    rule.id = 1
    rule.tables = tables
    rule.filter_type = RowLevelSecurityFilterType.BASE.value
    rule.subjects = []
    command = UpdateRLSRuleCommand(1, {"tables": [1], "subjects": [2]})
    updated = MagicMock()

    with (
        _patch_query("superset.commands.security.update", tables),
        patch(
            "superset.commands.security.update.RLSDAO.find_by_id",
            return_value=rule,
        ),
        patch(
            "superset.commands.security.update.populate_subject_list",
            return_value=subjects,
        ),
        patch(
            "superset.commands.security.utils.security_manager.can_access_datasource",
            return_value=True,
        ),
        patch(
            "superset.commands.security.update.RLSDAO.update",
            return_value=updated,
        ) as update,
        patch("superset.commands.security.update.db.session.flush"),
    ):
        assert command.run.__wrapped__(command) is updated

    update.assert_called_once()
    model, properties = update.call_args.args
    assert model is rule
    assert properties["tables"] == tables
    assert properties["subjects"] == subjects
    assert command._properties["tables"] == [1]  # noqa: SLF001
    assert command._properties["subjects"] == [2]  # noqa: SLF001


def test_update_rls_rule_rejects_duplicate_name() -> None:
    rule = MagicMock()
    rule.id = 1

    with (
        patch(
            "superset.commands.security.update.RLSDAO.find_by_id",
            return_value=rule,
        ),
        patch(
            "superset.commands.security.update.RLSDAO.validate_uniqueness",
            return_value=False,
        ) as validate_uniqueness,
    ):
        command = UpdateRLSRuleCommand(1, {"name": "dup"})
        with pytest.raises(ValidationError) as exc:
            command.validate()

    # The rule being updated is excluded from the uniqueness check.
    validate_uniqueness.assert_called_once_with("dup", 1)
    assert "name" in exc.value.messages


def test_update_rls_rule_allows_unchanged_name() -> None:
    """Saving a rule without renaming it must not be rejected as a duplicate."""
    rule = MagicMock()
    rule.id = 1
    rule.tables = _mock_tables(1)

    with (
        patch(
            "superset.commands.security.update.RLSDAO.find_by_id",
            return_value=rule,
        ),
        patch(
            "superset.commands.security.update.RLSDAO.validate_uniqueness",
            return_value=True,
        ) as validate_uniqueness,
        patch(
            "superset.commands.security.utils.security_manager.can_access_datasource",
            return_value=True,
        ),
    ):
        command = UpdateRLSRuleCommand(1, {"name": "same"})
        command.validate()

    validate_uniqueness.assert_called_once_with("same", 1)


def test_update_rls_rule_forbidden_when_no_datasource_access() -> None:
    tables = _mock_tables(1)

    with (
        _patch_query("superset.commands.security.update", tables),
        patch(
            "superset.commands.security.update.RLSDAO.find_by_id",
            return_value=MagicMock(),
        ),
        patch(
            "superset.commands.security.utils.security_manager.can_access_datasource",
            return_value=False,
        ) as can_access,
    ):
        command = UpdateRLSRuleCommand(1, {"tables": [1], "subjects": []})
        with pytest.raises(RLSDatasourceForbiddenError):
            command.validate()

    can_access.assert_called_once_with(datasource=tables[0])


def test_update_rls_rule_allowed_when_datasource_access() -> None:
    tables = _mock_tables(1)

    with (
        _patch_query("superset.commands.security.update", tables),
        patch(
            "superset.commands.security.update.RLSDAO.find_by_id",
            return_value=MagicMock(),
        ),
        patch(
            "superset.commands.security.utils.security_manager.can_access_datasource",
            return_value=True,
        ) as can_access,
    ):
        command = UpdateRLSRuleCommand(1, {"tables": [1], "subjects": []})
        _model, properties = command._validated_model_and_properties()  # noqa: SLF001

    can_access.assert_called_once_with(datasource=tables[0])
    assert properties["tables"] == tables
    assert command._properties["tables"] == [1]  # noqa: SLF001


def test_update_regular_rls_rule_requires_subjects() -> None:
    rule = MagicMock()
    rule.filter_type = RowLevelSecurityFilterType.REGULAR.value
    rule.subjects = []

    with patch(
        "superset.commands.security.update.RLSDAO.find_by_id",
        return_value=rule,
    ):
        command = UpdateRLSRuleCommand(1, {"subjects": []})
        with pytest.raises(ValidationError) as exc:
            command.validate()

    assert "subjects" in exc.value.messages


def test_update_rls_rule_partial_update_preserves_tables_and_subjects() -> None:
    """A partial update without tables/subjects must not clear those bindings.

    When the request body omits ``tables``/``subjects``, validation must not add
    those keys to the properties passed to the DAO, so the existing bindings
    are left untouched instead of being overwritten with empty lists.
    """
    rule = MagicMock()
    rule.tables = _mock_tables(1)
    with (
        patch(
            "superset.commands.security.update.RLSDAO.find_by_id",
            return_value=rule,
        ),
        patch(
            "superset.commands.security.update.populate_subject_list",
        ) as populate_subject_list,
        patch(
            "superset.commands.security.update.RLSDAO.validate_uniqueness",
            return_value=True,
        ),
        patch("superset.commands.security.update.db.session.query") as query,
        patch(
            "superset.commands.security.utils.security_manager.can_access_datasource",
            return_value=True,
        ),
    ):
        command = UpdateRLSRuleCommand(1, {"name": "new name"})
        _model, properties = command._validated_model_and_properties()  # noqa: SLF001

    # Omitted relationships are not resolved or written back.
    populate_subject_list.assert_not_called()
    query.assert_not_called()
    assert "tables" not in properties
    assert "subjects" not in properties
    assert properties["name"] == "new name"
    assert "tables" not in command._properties  # noqa: SLF001
    assert "subjects" not in command._properties  # noqa: SLF001
    assert command._properties["name"] == "new name"  # noqa: SLF001


def test_update_rls_rule_only_subjects_present_does_not_touch_tables() -> None:
    """Updating only ``subjects`` must not resolve or overwrite ``tables``."""
    rule = MagicMock()
    rule.tables = _mock_tables(1)
    with (
        patch(
            "superset.commands.security.update.RLSDAO.find_by_id",
            return_value=rule,
        ),
        patch(
            "superset.commands.security.update.populate_subject_list",
            return_value=["resolved-subject"],
        ) as populate_subject_list,
        patch("superset.commands.security.update.db.session.query") as query,
        patch(
            "superset.commands.security.utils.security_manager.can_access_datasource",
            return_value=True,
        ),
    ):
        command = UpdateRLSRuleCommand(1, {"subjects": [1]})
        _model, properties = command._validated_model_and_properties()  # noqa: SLF001

    populate_subject_list.assert_called_once_with([1], default_to_user=False)
    query.assert_not_called()
    assert properties["subjects"] == ["resolved-subject"]
    assert "tables" not in properties
    assert command._properties["subjects"] == [1]  # noqa: SLF001
    assert "tables" not in command._properties  # noqa: SLF001


def test_update_rls_rule_partial_update_enforces_access_on_existing_tables() -> None:
    """A partial update that omits ``tables`` still enforces datasource access.

    The rule's existing table bindings must be authorized so a caller cannot
    edit a rule tied to datasources they cannot access by simply omitting
    ``tables`` from the payload.
    """
    rule = MagicMock()
    rule.tables = _mock_tables(1)
    with (
        patch(
            "superset.commands.security.update.RLSDAO.find_by_id",
            return_value=rule,
        ),
        patch(
            "superset.commands.security.update.RLSDAO.validate_uniqueness",
            return_value=True,
        ),
        patch("superset.commands.security.update.db.session.query") as query,
        patch(
            "superset.commands.security.utils.security_manager.can_access_datasource",
            return_value=False,
        ) as can_access,
    ):
        command = UpdateRLSRuleCommand(1, {"name": "new name"})
        with pytest.raises(RLSDatasourceForbiddenError):
            command.validate()

    # Access is checked against the rule's existing tables, not a submitted set.
    can_access.assert_called_once_with(datasource=rule.tables[0])
    query.assert_not_called()


def test_update_rls_rule_forbidden_when_retargeting_away_from_denied_tables() -> None:
    """Rebinding a rule to accessible tables still requires its current ones.

    Otherwise a caller could lift a filter from a datasource they cannot access
    by replacing the rule's tables with tables they can access.
    """
    denied, granted = _mock_tables(1, 2)
    rule = MagicMock()
    rule.tables = [denied]
    with (
        _patch_query("superset.commands.security.update", [granted]),
        patch(
            "superset.commands.security.update.RLSDAO.find_by_id",
            return_value=rule,
        ),
        patch(
            "superset.commands.security.utils.security_manager.can_access_datasource",
            side_effect=lambda datasource: datasource is granted,
        ),
    ):
        command = UpdateRLSRuleCommand(1, {"tables": [2]})
        with pytest.raises(RLSDatasourceForbiddenError):
            command.validate()


def test_delete_rls_rule_forbidden_when_no_datasource_access() -> None:
    tables = _mock_tables(1)

    with (
        patch(
            "superset.commands.security.delete.RLSDAO.find_by_ids",
            return_value=[MagicMock()],
        ),
        patch(
            "superset.commands.security.delete.RLSDAO.find_tables",
            return_value=tables,
        ) as find_tables,
        patch(
            "superset.commands.security.utils.security_manager.can_access_datasource",
            return_value=False,
        ) as can_access,
    ):
        command = DeleteRLSRuleCommand([1])
        with pytest.raises(RLSDatasourceForbiddenError):
            command.validate()

    find_tables.assert_called_once_with([1])
    can_access.assert_called_once_with(datasource=tables[0])


def test_delete_rls_rule_allowed_when_datasource_access() -> None:
    tables = _mock_tables(1, 2)

    with (
        patch(
            "superset.commands.security.delete.RLSDAO.find_by_ids",
            return_value=[MagicMock()],
        ),
        patch(
            "superset.commands.security.delete.RLSDAO.find_tables",
            return_value=tables,
        ) as find_tables,
        patch(
            "superset.commands.security.utils.security_manager.can_access_datasource",
            return_value=True,
        ) as can_access,
    ):
        command = DeleteRLSRuleCommand([1])
        command.validate()

    # Access is checked for every datasource referenced by the rule.
    find_tables.assert_called_once_with([1])
    assert can_access.call_count == 2
