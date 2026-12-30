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
from datetime import datetime
from typing import Any
from unittest.mock import MagicMock, Mock

import pytest
from flask import g
from pytest_mock import MockerFixture

from superset.charts.schemas import ChartPutSchema
from superset.commands.chart.exceptions import (
    ChartForbiddenError,
    ChartInvalidError,
    ChartQueryContextDatasourceMismatchValidationError,
    DatasourceTypeUpdateRequiredValidationError,
)
from superset.commands.chart.update import UpdateChartCommand
from superset.commands.exceptions import (
    DatasourceNotFoundValidationError,
    DatasourceTypeInvalidError,
)
from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
from superset.exceptions import SupersetSecurityException
from superset.models.slice import Slice
from superset.semantic_layers.models import SemanticView
from superset.utils import json

pytestmark: pytest.MarkDecorator = pytest.mark.usefixtures("semantic_layers_enabled")


@pytest.mark.parametrize("datasource_type", ["table", "semantic_view"])
def test_update_rejects_null_type_without_mutating_chart(
    mocker: MockerFixture, datasource_type: str
) -> None:
    """Explicit empty types must fail before updating a chart or its permissions."""
    chart: Slice = Slice(
        id=1,
        datasource_id=42,
        datasource_type=datasource_type,
        perm="original datasource permission",
        catalog_perm="original catalog permission",
        schema_perm="original schema permission",
        is_managed_externally=False,
    )
    mocker.patch(
        "superset.commands.chart.update.ChartDAO.find_by_id", return_value=chart
    )
    mocker.patch("superset.commands.chart.update.security_manager.raise_for_editorship")
    mocker.patch("superset.commands.chart.update.compute_subjects")
    mocker.patch.object(g, "user", Mock(), create=True)
    update: Mock = mocker.patch("superset.commands.chart.update.ChartDAO.update")
    commit: Mock = mocker.patch("superset.db.session.commit")
    mocker.patch("superset.db.session.rollback")
    error: pytest.ExceptionInfo[ChartInvalidError]
    with pytest.raises(ChartInvalidError) as error:
        UpdateChartCommand(
            chart.id, ChartPutSchema().load({"datasource_type": None})
        ).run()

    assert any(
        isinstance(exception, DatasourceTypeUpdateRequiredValidationError)
        for exception in error.value._exceptions
    )
    update.assert_not_called()
    commit.assert_not_called()
    assert chart.datasource_id == 42
    assert chart.datasource_type == datasource_type
    assert chart.perm == "original datasource permission"
    assert chart.catalog_perm == "original catalog permission"
    assert chart.schema_perm == "original schema permission"


@pytest.mark.parametrize("datasource_type", ["table", "semantic_view"])
@pytest.mark.parametrize(
    "outcome", ["allowed", "denied", "missing", "no_id", "null_id"]
)
def test_type_only_update_checks_retained_datasource(
    mocker: MockerFixture, datasource_type: str, outcome: str
) -> None:
    """Changing only type must authorize the new kind at the stored ID."""
    chart: Mock = Mock(
        id=1,
        datasource_id=None if outcome == "no_id" else 42,
        datasource_type="table",
        is_managed_externally=False,
        tags=[],
        dashboards=[],
    )
    mocker.patch(
        "superset.commands.chart.update.ChartDAO.find_by_id", return_value=chart
    )
    mocker.patch("superset.commands.chart.update.security_manager.raise_for_editorship")
    mocker.patch("superset.commands.chart.update.compute_subjects")
    datasource: Mock = Mock()
    datasource.name = "semantic name"
    lookup: Mock = mocker.patch(
        "superset.commands.chart.update.get_datasource_by_id",
        return_value=datasource,
        side_effect=DatasourceNotFoundValidationError()
        if outcome == "missing"
        else None,
    )
    access: Mock = mocker.patch(
        "superset.commands.chart.update.security_manager.raise_for_access",
        side_effect=_access_exc() if outcome == "denied" else None,
    )
    command: UpdateChartCommand = UpdateChartCommand(
        1,
        {
            "datasource_type": datasource_type,
            **({"datasource_id": None} if outcome == "null_id" else {}),
        },
    )
    if outcome in {"missing", "no_id", "null_id"}:
        error: pytest.ExceptionInfo[ChartInvalidError]
        with pytest.raises(ChartInvalidError) as error:
            command.validate()
        assert any(
            isinstance(exception, DatasourceNotFoundValidationError)
            for exception in error.value._exceptions
        )
        access.assert_not_called()
    elif outcome == "denied":
        with pytest.raises(ChartForbiddenError):
            command.validate()
    else:
        _, properties, _ = command._validated_model_and_properties()
        assert properties["datasource_name"] == "semantic name"
    if outcome in {"no_id", "null_id"}:
        lookup.assert_not_called()
    else:
        lookup.assert_called_once_with(42, datasource_type)
    if outcome in {"allowed", "denied"}:
        access.assert_called_once_with(datasource=datasource)


def _editorship_exc() -> SupersetSecurityException:
    return SupersetSecurityException(
        SupersetError(
            error_type=SupersetErrorType.MISSING_OWNERSHIP_ERROR,
            message="User is not an editor of this chart",
            level=ErrorLevel.ERROR,
        )
    )


def _access_exc() -> SupersetSecurityException:
    return SupersetSecurityException(
        SupersetError(
            error_type=SupersetErrorType.CHART_SECURITY_ACCESS_ERROR,
            message="User does not have access to this chart",
            level=ErrorLevel.ERROR,
        )
    )


def test_update_chart_editorship_enforced_for_regular_update(
    mocker: MockerFixture,
) -> None:
    """Non-editors must not be able to update a chart via a regular payload."""
    find_by_id = mocker.patch("superset.commands.chart.update.ChartDAO.find_by_id")
    find_by_id.return_value = mocker.MagicMock(
        is_managed_externally=False, id=1, tags=[], dashboards=[]
    )
    raise_for_editorship = mocker.patch(
        "superset.commands.chart.update.security_manager.raise_for_editorship",
        side_effect=_editorship_exc(),
    )

    with pytest.raises(ChartForbiddenError):
        UpdateChartCommand(1, {"slice_name": "My Chart"}).validate()

    find_by_id.assert_called_once_with(1)
    raise_for_editorship.assert_called_once()


def test_update_chart_query_context_skips_editorship_check(
    mocker: MockerFixture,
) -> None:
    """A query-context-only update that backfills a missing context skips
    editorship but still requires chart access."""
    find_by_id = mocker.patch("superset.commands.chart.update.ChartDAO.find_by_id")
    find_by_id.return_value = mocker.MagicMock(
        is_managed_externally=False, id=1, tags=[], dashboards=[], query_context=None
    )
    raise_for_editorship = mocker.patch(
        "superset.commands.chart.update.security_manager.raise_for_editorship",
        side_effect=_editorship_exc(),
    )
    raise_for_access = mocker.patch(
        "superset.commands.chart.update.security_manager.raise_for_access",
    )

    UpdateChartCommand(
        1, {"query_context": "{}", "query_context_generation": True}
    ).validate()

    find_by_id.assert_called_once_with(1)
    raise_for_editorship.assert_not_called()
    raise_for_access.assert_called_once_with(chart=find_by_id.return_value)


def test_update_chart_query_context_requires_chart_access(
    mocker: MockerFixture,
) -> None:
    """A query-context-only update by someone without access to the chart is
    rejected, even though the editorship check is relaxed for this path."""
    find_by_id = mocker.patch("superset.commands.chart.update.ChartDAO.find_by_id")
    find_by_id.return_value = mocker.MagicMock(
        is_managed_externally=False, id=1, tags=[], dashboards=[]
    )
    mocker.patch(
        "superset.commands.chart.update.security_manager.raise_for_access",
        side_effect=_access_exc(),
    )

    with pytest.raises(ChartForbiddenError):
        UpdateChartCommand(
            1, {"query_context": "{}", "query_context_generation": True}
        ).validate()


@pytest.mark.parametrize("stored_query_context", [None, ""])
def test_update_chart_query_context_non_editor_with_access_allowed(
    mocker: MockerFixture, stored_query_context: str | None
) -> None:
    """A non-editor who has access to the chart (e.g. an alpha user with
    datasource access, or a report worker) can backfill a chart's missing query
    context: editorship is relaxed and ``raise_for_access`` does not deny."""
    find_by_id = mocker.patch("superset.commands.chart.update.ChartDAO.find_by_id")
    find_by_id.return_value = mocker.MagicMock(
        is_managed_externally=False,
        id=1,
        tags=[],
        dashboards=[],
        query_context=stored_query_context,
    )
    raise_for_editorship = mocker.patch(
        "superset.commands.chart.update.security_manager.raise_for_editorship",
        side_effect=_editorship_exc(),
    )
    # access check passes (no exception) -> the non-editor is permitted
    raise_for_access = mocker.patch(
        "superset.commands.chart.update.security_manager.raise_for_access",
    )

    UpdateChartCommand(
        1, {"query_context": "{}", "query_context_generation": True}
    ).validate()

    raise_for_editorship.assert_not_called()
    raise_for_access.assert_called_once_with(chart=find_by_id.return_value)


_STORED_QUERY_CONTEXT = json.dumps(
    {"datasource": {"id": 42, "type": "table"}, "queries": [{"columns": ["a"]}]}
)


def test_update_chart_query_context_non_editor_cannot_replace_stored_context(
    mocker: MockerFixture,
) -> None:
    """A query-context-only update only backfills a missing context: replacing
    one the chart already has needs editorship, like any other edit."""
    find_by_id = mocker.patch("superset.commands.chart.update.ChartDAO.find_by_id")
    find_by_id.return_value = mocker.MagicMock(
        is_managed_externally=False,
        id=1,
        tags=[],
        dashboards=[],
        datasource_id=42,
        datasource_type="table",
        query_context=_STORED_QUERY_CONTEXT,
    )
    raise_for_editorship = mocker.patch(
        "superset.commands.chart.update.security_manager.raise_for_editorship",
        side_effect=_editorship_exc(),
    )
    mocker.patch("superset.commands.chart.update.security_manager.raise_for_access")

    with pytest.raises(ChartForbiddenError):
        UpdateChartCommand(
            1, _query_context_payload({"id": 42, "type": "table"})
        ).validate()

    raise_for_editorship.assert_called_once_with(find_by_id.return_value)


def test_update_chart_query_context_editor_can_replace_stored_context(
    mocker: MockerFixture,
) -> None:
    """An editor may replace a chart's stored query context; chart access is
    still checked on this path."""
    find_by_id = mocker.patch("superset.commands.chart.update.ChartDAO.find_by_id")
    find_by_id.return_value = mocker.MagicMock(
        is_managed_externally=False,
        id=1,
        tags=[],
        dashboards=[],
        datasource_id=42,
        datasource_type="table",
        query_context=_STORED_QUERY_CONTEXT,
    )
    raise_for_editorship = mocker.patch(
        "superset.commands.chart.update.security_manager.raise_for_editorship"
    )
    raise_for_access = mocker.patch(
        "superset.commands.chart.update.security_manager.raise_for_access"
    )

    UpdateChartCommand(
        1, _query_context_payload({"id": 42, "type": "table"})
    ).validate()

    raise_for_editorship.assert_called_once_with(find_by_id.return_value)
    raise_for_access.assert_called_once_with(chart=find_by_id.return_value)


def test_update_chart_query_context_backfill_mismatched_datasource_is_rejected(
    mocker: MockerFixture,
) -> None:
    """A non-editor's backfill must still target the chart's own datasource."""
    find_by_id = mocker.patch("superset.commands.chart.update.ChartDAO.find_by_id")
    find_by_id.return_value = mocker.MagicMock(
        is_managed_externally=False,
        id=1,
        tags=[],
        dashboards=[],
        datasource_id=42,
        datasource_type="table",
        query_context=None,
    )
    mocker.patch(
        "superset.commands.chart.update.security_manager.raise_for_editorship",
        side_effect=_editorship_exc(),
    )
    mocker.patch("superset.commands.chart.update.security_manager.raise_for_access")

    with pytest.raises(ChartInvalidError):
        UpdateChartCommand(
            1, _query_context_payload({"id": 99, "type": "table"})
        ).validate()


def test_update_chart_query_context_denied_for_guest_user(
    mocker: MockerFixture,
) -> None:
    """An embedded guest token holds no write capability on any resource, so a
    query-context-only update is refused before the access check even though
    ``raise_for_access`` admits a guest for the charts its dashboard embeds."""
    # The guest deny raises before any chart attribute is read, so the default
    # MagicMock the patch installs is enough of a model here.
    mocker.patch("superset.commands.chart.update.ChartDAO.find_by_id")
    mocker.patch(
        "superset.commands.chart.update.security_manager.is_guest_user",
        return_value=True,
    )
    raise_for_access = mocker.patch(
        "superset.commands.chart.update.security_manager.raise_for_access",
    )

    with pytest.raises(ChartForbiddenError):
        UpdateChartCommand(
            1, {"query_context": "{}", "query_context_generation": True}
        ).validate()

    raise_for_access.assert_not_called()


def test_update_chart_editor_can_perform_regular_update(
    mocker: MockerFixture,
) -> None:
    """Chart editors can perform regular updates and pass editor changes."""
    editor = mocker.MagicMock(id=1)
    find_by_id = mocker.patch("superset.commands.chart.update.ChartDAO.find_by_id")
    chart = mocker.MagicMock(
        is_managed_externally=False, id=1, tags=[], dashboards=[], editors=[editor]
    )
    find_by_id.return_value = chart
    raise_for_editorship = mocker.patch(
        "superset.commands.chart.update.security_manager.raise_for_editorship"
    )
    compute_subjects = mocker.patch("superset.commands.chart.update.compute_subjects")

    UpdateChartCommand(1, {"slice_name": "Renamed Chart", "editors": [2]}).validate()

    find_by_id.assert_called_once_with(1)
    raise_for_editorship.assert_called_once()
    compute_subjects.assert_called_once()
    properties = compute_subjects.call_args.args[1]
    exceptions = compute_subjects.call_args.args[2]
    assert properties["editors"] == [2]
    assert exceptions == []


def _editor_update_chart_named(mocker: MockerFixture, slice_name: str) -> MagicMock:
    """Patch an editor-path update of a chart whose stored name is ``slice_name``."""
    chart: MagicMock = mocker.MagicMock(
        is_managed_externally=False,
        id=1,
        tags=[],
        dashboards=[],
        slice_name=slice_name,
    )
    mocker.patch(
        "superset.commands.chart.update.ChartDAO.find_by_id", return_value=chart
    )
    mocker.patch("superset.commands.chart.update.security_manager.raise_for_editorship")
    mocker.patch("superset.commands.chart.update.compute_subjects")
    return chart


@pytest.mark.parametrize("name", ["   ", "\t\u00a0 ", "\ufeff"])
def test_update_chart_accepts_unchanged_blank_name(
    name: str, mocker: MockerFixture, app_context: None
) -> None:
    """Clients that resend the whole chart (Explore's overwrite save, the
    properties modal) send the stored name back, so a chart whose name is
    already blank must stay editable. The payload goes through the PUT schema
    first, as it does in the API."""
    _editor_update_chart_named(mocker, name)

    properties = ChartPutSchema().load({"slice_name": name, "description": "new"})
    UpdateChartCommand(1, properties).validate()


@pytest.mark.parametrize("existing_name", ["Sales", "   "])
def test_update_chart_rejects_changing_name_to_whitespace(
    existing_name: str, mocker: MockerFixture, app_context: None
) -> None:
    """A new whitespace-only name is rejected under "slice_name", even when
    it replaces a different blank one."""
    _editor_update_chart_named(mocker, existing_name)

    properties = ChartPutSchema().load({"slice_name": "\t\u00a0 "})
    with pytest.raises(ChartInvalidError) as exc_info:
        UpdateChartCommand(1, properties).validate()
    assert exc_info.value.normalized_messages() == {
        "slice_name": ["Name cannot consist of whitespace only."]
    }


@pytest.mark.parametrize("name", ["", None, "  Sales chart  "])
def test_update_chart_accepts_new_empty_or_padded_name(
    name: str | None, mocker: MockerFixture, app_context: None
) -> None:
    """Empty and null names stay allowed on PUT, as before, and a real name
    keeps its surrounding whitespace."""
    _editor_update_chart_named(mocker, "Sales")

    properties = ChartPutSchema().load({"slice_name": name})
    UpdateChartCommand(1, properties).validate()
    assert properties["slice_name"] == name


def _query_context_payload(datasource: object) -> dict[str, object]:
    """Build a query-context-only update payload targeting ``datasource``."""
    return {
        "query_context": json.dumps({"datasource": datasource, "queries": []}),
        "query_context_generation": True,
    }


@pytest.mark.parametrize(
    "datasource_type",
    [
        "table",
        "semantic_view",
        "query",  # non-table datasource types must also be accepted when matching
    ],
)
def test_update_chart_query_context_matching_datasource_is_allowed(
    mocker: MockerFixture,
    datasource_type: str,
) -> None:
    """A query context that targets the chart's own datasource is accepted."""
    find_by_id = mocker.patch("superset.commands.chart.update.ChartDAO.find_by_id")
    find_by_id.return_value = mocker.MagicMock(
        is_managed_externally=False,
        id=1,
        tags=[],
        dashboards=[],
        datasource_id=42,
        datasource_type=datasource_type,
    )
    mocker.patch("superset.commands.chart.update.security_manager.raise_for_editorship")
    mocker.patch("superset.commands.chart.update.security_manager.raise_for_access")

    UpdateChartCommand(
        1, _query_context_payload({"id": 42, "type": datasource_type})
    ).validate()


@pytest.mark.parametrize(
    "datasource",
    [
        {"id": 99, "type": "table"},  # different id
        {"id": 42, "type": "query"},  # different type
        {"id": "99", "type": "table"},  # different id as string
        {"id": 42},  # matching id but missing type
        {"id": "5f7b3c1a-...-uuid", "type": "table"},  # non-numeric id
    ],
)
def test_update_chart_query_context_mismatched_datasource_is_rejected(
    mocker: MockerFixture,
    datasource: dict[str, object],
) -> None:
    """A query context pointing at a different datasource is rejected with a 4xx."""
    find_by_id = mocker.patch("superset.commands.chart.update.ChartDAO.find_by_id")
    find_by_id.return_value = mocker.MagicMock(
        is_managed_externally=False,
        id=1,
        tags=[],
        dashboards=[],
        datasource_id=42,
        datasource_type="table",
    )
    mocker.patch("superset.commands.chart.update.security_manager.raise_for_editorship")
    mocker.patch("superset.commands.chart.update.security_manager.raise_for_access")

    with pytest.raises(ChartInvalidError):
        UpdateChartCommand(1, _query_context_payload(datasource)).validate()


@pytest.mark.parametrize(
    "query_context",
    [
        "{}",  # no datasource key
        '{"datasource": null}',  # null datasource
        "not-json",  # unparseable payload
    ],
)
def test_update_chart_query_context_without_datasource_is_allowed(
    mocker: MockerFixture,
    query_context: str,
) -> None:
    """Payloads with no verifiable datasource fall back to the chart's own."""
    find_by_id = mocker.patch("superset.commands.chart.update.ChartDAO.find_by_id")
    find_by_id.return_value = mocker.MagicMock(
        is_managed_externally=False,
        id=1,
        tags=[],
        dashboards=[],
        datasource_id=42,
        datasource_type="table",
    )
    mocker.patch("superset.commands.chart.update.security_manager.raise_for_editorship")
    mocker.patch("superset.commands.chart.update.security_manager.raise_for_access")

    UpdateChartCommand(
        1,
        {"query_context": query_context, "query_context_generation": True},
    ).validate()


def _editor_update_chart(mocker: MockerFixture) -> MagicMock:
    """Patch an editor-path update of a chart bound to table 42."""
    chart: MagicMock = mocker.MagicMock(
        is_managed_externally=False,
        id=1,
        tags=[],
        dashboards=[],
        datasource_id=42,
        datasource_type="table",
    )
    mocker.patch(
        "superset.commands.chart.update.ChartDAO.find_by_id", return_value=chart
    )
    mocker.patch("superset.commands.chart.update.security_manager.raise_for_editorship")
    mocker.patch(
        "superset.commands.chart.update.compute_subjects",
        side_effect=lambda model, properties, exceptions: None,
    )
    return chart


def test_update_chart_editor_query_context_foreign_datasource_is_rejected(
    mocker: MockerFixture,
) -> None:
    """Reject an editor update whose query context targets another datasource.

    The background save (``query_context_generation``) already had this check;
    without it the stored context would run against an unrelated datasource.
    """
    chart: MagicMock = _editor_update_chart(mocker)
    update: Mock = mocker.patch("superset.commands.chart.update.ChartDAO.update")

    error: pytest.ExceptionInfo[ChartInvalidError]
    with pytest.raises(ChartInvalidError) as error:
        UpdateChartCommand(
            chart.id,
            {
                "query_context": json.dumps(
                    {"datasource": {"id": 99, "type": "table"}, "queries": []}
                )
            },
        ).run()

    assert any(
        isinstance(ex, ChartQueryContextDatasourceMismatchValidationError)
        for ex in error.value._exceptions
    )
    update.assert_not_called()


def test_update_chart_editor_query_context_same_datasource_is_allowed(
    mocker: MockerFixture,
) -> None:
    """An editor saving a query context for the chart's own datasource passes."""
    chart: MagicMock = _editor_update_chart(mocker)

    UpdateChartCommand(
        chart.id,
        {
            "slice_name": "Renamed",
            "query_context": json.dumps(
                {"datasource": {"id": 42, "type": "table"}, "queries": []}
            ),
        },
    ).validate()


@pytest.mark.parametrize(
    ("query_context_datasource", "allowed"),
    [
        ({"id": 7, "type": "semantic_view"}, True),  # the newly chosen source
        ({"id": 42, "type": "table"}, False),  # the chart's previous source
    ],
)
def test_update_chart_editor_query_context_follows_datasource_change(
    mocker: MockerFixture,
    query_context_datasource: dict[str, object],
    allowed: bool,
) -> None:
    """Bind the query context to the datasource this update switches to."""
    chart: MagicMock = _editor_update_chart(mocker)
    datasource: MagicMock = mocker.MagicMock(spec=SemanticView)
    datasource.name = "my_semantic_view"
    mocker.patch(
        "superset.commands.chart.update.get_datasource_by_id",
        return_value=datasource,
    )
    mocker.patch("superset.commands.chart.update.security_manager.raise_for_access")
    command: UpdateChartCommand = UpdateChartCommand(
        chart.id,
        {
            "datasource_id": 7,
            "datasource_type": "semantic_view",
            "query_context": json.dumps(
                {"datasource": query_context_datasource, "queries": []}
            ),
        },
    )

    if allowed:
        command.validate()
    else:
        error: pytest.ExceptionInfo[ChartInvalidError]
        with pytest.raises(ChartInvalidError) as error:
            command.validate()
        assert any(
            isinstance(ex, ChartQueryContextDatasourceMismatchValidationError)
            for ex in error.value._exceptions
        )


@pytest.mark.parametrize(
    ("query_context_type", "allowed"),
    [("semantic_view", True), ("table", False)],
)
def test_update_chart_editor_query_context_follows_type_only_change(
    mocker: MockerFixture,
    query_context_type: str,
    allowed: bool,
) -> None:
    """A type-only change binds the context to the new namespace and existing id."""
    chart: MagicMock = _editor_update_chart(mocker)
    datasource: MagicMock = mocker.MagicMock(spec=SemanticView)
    datasource.name = "my_semantic_view"
    mocker.patch(
        "superset.commands.chart.update.get_datasource_by_id",
        return_value=datasource,
    )
    mocker.patch("superset.commands.chart.update.security_manager.raise_for_access")
    command: UpdateChartCommand = UpdateChartCommand(
        chart.id,
        {
            "datasource_type": "semantic_view",
            "query_context": json.dumps(
                {"datasource": {"id": 42, "type": query_context_type}, "queries": []}
            ),
        },
    )

    if allowed:
        command.validate()
    else:
        error: pytest.ExceptionInfo[ChartInvalidError]
        with pytest.raises(ChartInvalidError) as error:
            command.validate()
        assert any(
            isinstance(ex, ChartQueryContextDatasourceMismatchValidationError)
            for ex in error.value._exceptions
        )


@pytest.mark.parametrize("datasource_type", ["query", "bogus"])
def test_update_chart_rejects_repointing_to_non_table_datasource(
    mocker: MockerFixture, datasource_type: str
) -> None:
    """Repointing a chart's datasource_id must be rejected the same way
    CreateChartCommand rejects it (apache/superset#29697): Slice.datasource
    only ever resolves the ``table`` relationship, so repointing at a query
    datasource would "succeed" but leave the chart permanently unable to
    render. (``saved_query`` is a supported chart datasource type -- see
    ``test_access_checks.py``.) This is a regular (non-query-context)
    update, so it goes through editorship + compute_subjects, unlike the
    query-context-only tests above."""
    find_by_id = mocker.patch("superset.commands.chart.update.ChartDAO.find_by_id")
    find_by_id.return_value = mocker.MagicMock(
        is_managed_externally=False, id=1, tags=[], dashboards=[]
    )
    mocker.patch("superset.commands.chart.update.security_manager.raise_for_editorship")
    mocker.patch(
        "superset.commands.chart.update.compute_subjects",
        side_effect=lambda model, properties, exceptions: None,
    )
    get_datasource_by_id = mocker.patch(
        "superset.commands.chart.update.get_datasource_by_id"
    )

    with pytest.raises(ChartInvalidError) as exc_info:
        UpdateChartCommand(
            1, {"datasource_id": 11, "datasource_type": datasource_type}
        ).validate()

    assert any(
        isinstance(ex, DatasourceTypeInvalidError) for ex in exc_info.value._exceptions
    )
    get_datasource_by_id.assert_not_called()


def test_update_chart_accepts_semantic_view_datasource(
    mocker: MockerFixture,
) -> None:
    """Repointing a chart at a SIP-182 semantic view must be accepted: the
    view is a first-class resolvable datasource (Slice resolves it through
    the type-guarded ``semantic_view`` relationship), so the non-table guard
    must explicitly allow it (apache/superset#44167)."""
    find_by_id = mocker.patch("superset.commands.chart.update.ChartDAO.find_by_id")
    find_by_id.return_value = mocker.MagicMock(
        is_managed_externally=False, id=1, tags=[], dashboards=[]
    )
    mocker.patch("superset.commands.chart.update.security_manager.raise_for_editorship")
    mocker.patch(
        "superset.commands.chart.update.compute_subjects",
        side_effect=lambda model, properties, exceptions: None,
    )
    datasource = mocker.MagicMock(spec=SemanticView)
    datasource.name = "my_semantic_view"
    get_datasource_by_id = mocker.patch(
        "superset.commands.chart.update.get_datasource_by_id",
        return_value=datasource,
    )
    raise_for_access = mocker.patch(
        "superset.commands.chart.update.security_manager.raise_for_access"
    )

    cmd = UpdateChartCommand(
        1, {"datasource_id": 11, "datasource_type": "semantic_view"}
    )
    _, properties, _ = cmd._validated_model_and_properties()

    get_datasource_by_id.assert_called_once_with(11, "semantic_view")
    raise_for_access.assert_called_once_with(datasource=datasource)
    assert properties["datasource_name"] == "my_semantic_view"


def test_update_chart_repoints_to_saved_query_datasource(
    mocker: MockerFixture,
) -> None:
    """Repointing a chart's ``datasource_id`` at a real ``SavedQuery`` must
    be accepted and use the effective (newly-supplied) id for the lookup,
    deriving ``datasource_name`` from the query's ``label``.

    Regression test for apache/superset#29697's update-command path, which
    ``test_access_checks.py`` only covers for ``CreateChartCommand``. Uses a
    real ``SavedQuery`` (not a mock) like ``test_access_checks.py`` does, so
    an ``AttributeError`` from a missing ``.name`` would surface here too.
    """
    from superset.models.sql_lab import SavedQuery

    find_by_id = mocker.patch("superset.commands.chart.update.ChartDAO.find_by_id")
    find_by_id.return_value = mocker.MagicMock(
        is_managed_externally=False,
        id=1,
        tags=[],
        dashboards=[],
        datasource_id=42,
        datasource_type="table",
    )
    mocker.patch("superset.commands.chart.update.security_manager.raise_for_editorship")
    mocker.patch(
        "superset.commands.chart.update.compute_subjects",
        side_effect=lambda model, properties, exceptions: None,
    )
    saved_query = SavedQuery(label="My saved query")
    mocker.patch(
        "superset.commands.chart.utils.security_manager.can_access_all_queries",
        return_value=True,
    )
    get_datasource_by_id = mocker.patch(
        "superset.commands.chart.update.get_datasource_by_id",
        return_value=saved_query,
    )
    raise_for_access = mocker.patch(
        "superset.commands.chart.update.security_manager.raise_for_access"
    )

    cmd = UpdateChartCommand(1, {"datasource_id": 11, "datasource_type": "saved_query"})
    _, properties, _ = cmd._validated_model_and_properties()

    # The effective id is the newly-supplied 11, not the chart's stored 42.
    get_datasource_by_id.assert_called_once_with(11, "saved_query")
    raise_for_access.assert_called_once_with(
        datasource=saved_query, allow_editorship=False
    )
    assert properties["datasource_name"] == "My saved query"


def test_update_chart_rejects_access_denied_saved_query_datasource(
    mocker: MockerFixture,
) -> None:
    """Repointing a chart at a saved query the user cannot access must raise
    ``ChartForbiddenError``, same as any other datasource type.
    """
    from superset.models.sql_lab import SavedQuery

    find_by_id = mocker.patch("superset.commands.chart.update.ChartDAO.find_by_id")
    find_by_id.return_value = mocker.MagicMock(
        is_managed_externally=False,
        id=1,
        tags=[],
        dashboards=[],
        datasource_id=42,
        datasource_type="table",
    )
    mocker.patch("superset.commands.chart.update.security_manager.raise_for_editorship")
    mocker.patch(
        "superset.commands.chart.update.compute_subjects",
        side_effect=lambda model, properties, exceptions: None,
    )
    saved_query = SavedQuery(label="My saved query")
    mocker.patch(
        "superset.commands.chart.utils.security_manager.can_access_all_queries",
        return_value=True,
    )
    mocker.patch(
        "superset.commands.chart.update.get_datasource_by_id",
        return_value=saved_query,
    )
    mocker.patch(
        "superset.commands.chart.update.security_manager.raise_for_access",
        side_effect=_access_exc(),
    )

    with pytest.raises(ChartForbiddenError):
        UpdateChartCommand(
            1, {"datasource_id": 11, "datasource_type": "saved_query"}
        ).validate()


def test_update_chart_missing_datasource_type_keeps_required_error(
    mocker: MockerFixture,
) -> None:
    """When datasource_id is given without datasource_type, the response
    must keep reporting DatasourceTypeUpdateRequiredValidationError
    ("Datasource type is required") rather than having it overwritten by
    DatasourceTypeInvalidError ("Datasource type is invalid") -- both
    exceptions key their message under ``datasource_type``, and
    normalized_messages() only keeps the last one written for a given key."""
    find_by_id = mocker.patch("superset.commands.chart.update.ChartDAO.find_by_id")
    find_by_id.return_value = mocker.MagicMock(
        is_managed_externally=False, id=1, tags=[], dashboards=[]
    )
    mocker.patch("superset.commands.chart.update.security_manager.raise_for_editorship")
    mocker.patch(
        "superset.commands.chart.update.compute_subjects",
        side_effect=lambda model, properties, exceptions: None,
    )
    get_datasource_by_id = mocker.patch(
        "superset.commands.chart.update.get_datasource_by_id"
    )

    with pytest.raises(ChartInvalidError) as exc_info:
        UpdateChartCommand(1, {"datasource_id": 11}).validate()

    assert any(
        isinstance(ex, DatasourceTypeUpdateRequiredValidationError)
        for ex in exc_info.value._exceptions
    )
    assert not any(
        isinstance(ex, DatasourceTypeInvalidError) for ex in exc_info.value._exceptions
    )
    get_datasource_by_id.assert_not_called()


@pytest.mark.parametrize("datasource_type", ["query", "bogus"])
def test_update_chart_rejects_type_only_non_table_datasource(
    mocker: MockerFixture, datasource_type: str
) -> None:
    """A type-only update (datasource_type given without datasource_id)
    must be rejected the same way a repointing update is: leaving
    datasource_id untouched while flipping datasource_type away from
    ``table`` would still break Slice.datasource, since its relationship
    only ever resolves the ``table`` type."""
    find_by_id = mocker.patch("superset.commands.chart.update.ChartDAO.find_by_id")
    find_by_id.return_value = mocker.MagicMock(
        is_managed_externally=False, id=1, tags=[], dashboards=[]
    )
    mocker.patch("superset.commands.chart.update.security_manager.raise_for_editorship")
    mocker.patch(
        "superset.commands.chart.update.compute_subjects",
        side_effect=lambda model, properties, exceptions: None,
    )
    get_datasource_by_id = mocker.patch(
        "superset.commands.chart.update.get_datasource_by_id"
    )

    with pytest.raises(ChartInvalidError) as exc_info:
        UpdateChartCommand(1, {"datasource_type": datasource_type}).validate()

    assert any(
        isinstance(ex, DatasourceTypeInvalidError) for ex in exc_info.value._exceptions
    )
    get_datasource_by_id.assert_not_called()


def test_update_chart_touches_newly_linked_dashboards(
    mocker: MockerFixture,
) -> None:
    """Issue #44305: Adding new dashboards to a chart touches audit metadata."""
    seeded_changed_on: datetime = datetime(2020, 1, 1)
    existing_dashboard = MagicMock(id=1, changed_on=seeded_changed_on, changed_by=None)
    new_dashboard = MagicMock(
        id=2,
        is_managed_externally=False,
        changed_on=seeded_changed_on,
        changed_by=None,
    )

    chart = MagicMock(
        is_managed_externally=False,
        id=10,
        tags=[],
        dashboards=[existing_dashboard],
        datasource_id=42,
        datasource_type="table",
    )
    mocker.patch(
        "superset.commands.chart.update.ChartDAO.find_by_id",
        return_value=chart,
    )

    def _find_dashboards_by_ids(ids: list[int], **kwargs: Any) -> list[Any]:
        lookup = {1: existing_dashboard, 2: new_dashboard}
        return [lookup[i] for i in ids if i in lookup]

    mocker.patch(
        "superset.commands.chart.update.DashboardDAO.find_by_ids",
        side_effect=_find_dashboards_by_ids,
    )
    mocker.patch(
        "superset.commands.chart.update.security_manager.raise_for_editorship",
    )
    mocker.patch(
        "superset.commands.chart.update.security_manager.is_editor",
        return_value=True,
    )
    mocker.patch(
        "superset.commands.chart.update.compute_subjects",
        side_effect=lambda model, properties, exceptions: None,
    )
    mocker.patch(
        "superset.commands.chart.update.ChartDAO.update",
        return_value=chart,
    )

    user = MagicMock()
    g.user = user

    cmd = UpdateChartCommand(10, {"dashboards": [1, 2]})
    cmd.run()

    # The existing dashboard should NOT be touched
    assert existing_dashboard.changed_on == seeded_changed_on
    assert existing_dashboard.changed_by is None
    # The newly linked dashboard MUST be touched
    assert new_dashboard.changed_on > seeded_changed_on
    assert new_dashboard.changed_by == user


def test_update_chart_does_not_touch_unchanged_dashboards(
    mocker: MockerFixture,
) -> None:
    """Updating a chart without changing dashboard attachments does not touch them."""
    seeded_changed_on: datetime = datetime(2020, 1, 1)
    existing_dashboard = MagicMock(id=1, changed_on=seeded_changed_on, changed_by=None)

    chart = MagicMock(
        is_managed_externally=False,
        id=10,
        tags=[],
        dashboards=[existing_dashboard],
        datasource_id=42,
        datasource_type="table",
    )
    mocker.patch(
        "superset.commands.chart.update.ChartDAO.find_by_id",
        return_value=chart,
    )
    mocker.patch(
        "superset.commands.chart.update.DashboardDAO.find_by_ids",
        return_value=[existing_dashboard],
    )
    mocker.patch(
        "superset.commands.chart.update.security_manager.raise_for_editorship",
    )
    mocker.patch(
        "superset.commands.chart.update.compute_subjects",
        side_effect=lambda model, properties, exceptions: None,
    )
    mocker.patch(
        "superset.commands.chart.update.ChartDAO.update",
        return_value=chart,
    )

    user = MagicMock()
    g.user = user

    cmd = UpdateChartCommand(10, {"dashboards": [1]})
    cmd.run()

    # The unchanged dashboard should remain untouched
    assert existing_dashboard.changed_on == seeded_changed_on
    assert existing_dashboard.changed_by is None


def test_update_chart_touches_dashboards_when_removed(
    mocker: MockerFixture,
) -> None:
    """Issue #44305: Removing a chart from a dashboard touches that dashboard."""
    seeded_changed_on: datetime = datetime(2020, 1, 1)
    d1 = MagicMock(id=1, changed_on=seeded_changed_on, changed_by=None)
    d2 = MagicMock(id=2, changed_on=seeded_changed_on, changed_by=None)

    chart = MagicMock(
        is_managed_externally=False,
        id=10,
        tags=[],
        dashboards=[d1, d2],
        datasource_id=42,
        datasource_type="table",
    )
    mocker.patch(
        "superset.commands.chart.update.ChartDAO.find_by_id",
        return_value=chart,
    )
    mocker.patch(
        "superset.commands.chart.update.DashboardDAO.find_by_ids",
        return_value=[d1],
    )
    mocker.patch(
        "superset.commands.chart.update.security_manager.raise_for_editorship",
    )
    mocker.patch(
        "superset.commands.chart.update.compute_subjects",
        side_effect=lambda model, properties, exceptions: None,
    )
    mocker.patch(
        "superset.commands.chart.update.ChartDAO.update",
        return_value=chart,
    )

    user = MagicMock()
    g.user = user

    # Keep only d1, removing d2
    cmd = UpdateChartCommand(10, {"dashboards": [1]})
    cmd.run()

    # The dashboard that keeps the chart is untouched
    assert d1.changed_on == seeded_changed_on
    assert d1.changed_by is None
    # The dashboard the chart was removed from is touched
    assert d2.changed_on > seeded_changed_on
    assert d2.changed_by == user


def test_update_chart_without_dashboards_in_payload_leaves_dashboards_untouched(
    mocker: MockerFixture,
) -> None:
    """Updates that do not alter dashboard links do not evaluate dashboard touches."""
    seeded_changed_on: datetime = datetime(2020, 1, 1)
    dashboard = MagicMock(id=1, changed_on=seeded_changed_on, changed_by=None)
    chart = MagicMock(
        is_managed_externally=False,
        id=10,
        tags=[],
        dashboards=[dashboard],
        datasource_id=42,
        datasource_type="table",
    )
    mocker.patch(
        "superset.commands.chart.update.ChartDAO.find_by_id",
        return_value=chart,
    )
    mocker.patch(
        "superset.commands.chart.update.security_manager.raise_for_editorship",
    )
    mocker.patch(
        "superset.commands.chart.update.compute_subjects",
        side_effect=lambda model, properties, exceptions: None,
    )
    mocker.patch(
        "superset.commands.chart.update.ChartDAO.update",
        return_value=chart,
    )

    g.user = MagicMock()
    cmd = UpdateChartCommand(10, {"slice_name": "Renamed only"})
    cmd.run()

    assert dashboard.changed_on == seeded_changed_on
    assert dashboard.changed_by is None


def test_update_chart_touches_dashboards_when_removed_in_no_user_context(
    mocker: MockerFixture,
) -> None:
    """Issue #44305: Removing a chart without active user preserves audit metadata."""
    seeded_changed_on: datetime = datetime(2020, 1, 1)
    prior_user = MagicMock()
    d1 = MagicMock(
        id=1,
        changed_on=seeded_changed_on,
        changed_by=prior_user,
        changed_by_fk=1,
    )
    d2 = MagicMock(
        id=2,
        changed_on=seeded_changed_on,
        changed_by=prior_user,
        changed_by_fk=2,
    )

    chart = MagicMock(
        is_managed_externally=False,
        id=10,
        tags=[],
        dashboards=[d1, d2],
        datasource_id=42,
        datasource_type="table",
    )
    mocker.patch(
        "superset.commands.chart.update.ChartDAO.find_by_id",
        return_value=chart,
    )
    mocker.patch(
        "superset.commands.chart.update.DashboardDAO.find_by_ids",
        return_value=[d1],
    )
    mocker.patch(
        "superset.commands.chart.update.security_manager.raise_for_editorship",
    )
    mocker.patch(
        "superset.commands.chart.update.compute_subjects",
        side_effect=lambda model, properties, exceptions: None,
    )
    mocker.patch(
        "superset.commands.chart.update.ChartDAO.update",
        return_value=chart,
    )

    g.user = None

    # Keep only d1, removing d2
    cmd = UpdateChartCommand(10, {"dashboards": [1]})
    cmd.run()

    # The dashboard that keeps the chart is untouched
    assert d1.changed_on == seeded_changed_on
    assert d1.changed_by == prior_user
    assert d1.changed_by_fk == 1
    # The dashboard the chart was removed from is touched and attribution is preserved
    assert d2.changed_on > seeded_changed_on
    assert d2.changed_by == prior_user
    assert d2.changed_by_fk == 2


@pytest.mark.parametrize(
    ("properties", "cleared"),
    [
        ({"datasource_id": 99, "datasource_type": "table"}, True),
        ({"datasource_type": "semantic_view"}, True),
        ({"datasource_id": 42, "datasource_type": "table"}, False),
        ({"description": "A different description"}, False),
        (
            {"datasource_id": 99, "datasource_type": "table", "query_context": None},
            True,
        ),
        (
            {"datasource_id": 99, "datasource_type": "table", "query_context": "{}"},
            False,
        ),
    ],
)
def test_update_clears_context_only_for_repoint_without_replacement(
    mocker: MockerFixture, properties: dict[str, Any], cleared: bool
) -> None:
    """Only an omitted context on a datasource change is implicitly cleared."""
    _editor_update_chart(mocker)
    chart: Slice = Slice(
        id=1,
        datasource_id=42,
        datasource_type="table",
        is_managed_externally=False,
        query_context=None,
    )
    mocker.patch(
        "superset.commands.chart.update.ChartDAO.find_by_id", return_value=chart
    )
    mocker.patch("superset.commands.chart.update.get_datasource_by_id")
    mocker.patch("superset.commands.chart.update.raise_for_chart_datasource_access")
    mocker.patch("superset.commands.chart.update.raise_for_saved_query_ownership")
    mocker.patch.object(g, "user", Mock(), create=True)
    execute: Mock = mocker.patch(
        "superset.db.session.execute", return_value=Mock(rowcount=1)
    )
    mocker.patch("superset.db.session.commit")
    update: Mock = mocker.patch("superset.commands.chart.update.ChartDAO.update")
    UpdateChartCommand(chart.id, properties).run()
    saved: dict[str, Any] = update.call_args.args[1]
    if {"datasource_id", "datasource_type", "query_context"} & properties.keys():
        execute.assert_called_once()
    else:
        execute.assert_not_called()
    if cleared:
        assert "query_context" in saved
        assert saved["query_context"] is None
    elif "query_context" in properties:
        assert saved["query_context"] == properties["query_context"]
    else:
        assert "query_context" not in saved
