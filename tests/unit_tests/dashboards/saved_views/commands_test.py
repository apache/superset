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
"""Commands for a user's saved dashboard views, against an in-memory database."""

from __future__ import annotations

from collections.abc import Iterator
from decimal import Decimal
from typing import Any
from unittest.mock import MagicMock

import pytest
from pytest_mock import MockerFixture
from sqlalchemy.orm.session import Session

from superset.utils import json

FILTER_REGION = "NATIVE_FILTER-region"
FILTER_QUARTER = "NATIVE_FILTER-quarter"
BASE = "superset.commands.dashboard.saved_view.base"
RESOLVE = "superset.commands.dashboard.saved_view.resolve"


def _select_filter(filter_id: str, name: str, column: str) -> dict[str, Any]:
    return {
        "id": filter_id,
        "name": name,
        "type": "NATIVE_FILTER",
        "filterType": "filter_select",
        "targets": [{"datasetId": 7, "column": {"name": column}}],
        "controlValues": {},
    }


def _select_mask(filter_id: str, column: str, values: list[Any]) -> dict[str, Any]:
    return {
        "extraFormData": {"filters": [{"col": column, "op": "IN", "val": values}]},
        "filterState": {"value": values, "label": ", ".join(map(str, values))},
        "ownState": {},
    }


@pytest.fixture
def users(session: Session) -> list[Any]:
    from flask_appbuilder.security.sqla.models import User

    from superset.models.dashboard import Dashboard

    engine = session.get_bind()
    Dashboard.metadata.create_all(engine)  # pylint: disable=no-member
    created = [
        User(
            id=user_id,
            username=f"viewer{user_id}",
            first_name="A",
            last_name="B",
            email=f"viewer{user_id}@example.org",
            active=True,
        )
        for user_id in (1, 2)
    ]
    session.add_all(created)
    session.commit()
    return created


@pytest.fixture
def dashboard(session: Session, users: list[Any], mocker: MockerFixture) -> Any:
    from superset.models.dashboard import Dashboard

    dash = Dashboard(
        id=100,
        dashboard_title="Sales",
        slug="sales",
        published=True,
        json_metadata=json.dumps(
            {
                "native_filter_configuration": [
                    _select_filter(FILTER_REGION, "Region", "region"),
                    _select_filter(FILTER_QUARTER, "Quarter", "quarter"),
                    {"id": "DIVIDER-1", "type": "DIVIDER", "title": "x"},
                ]
            }
        ),
    )
    session.add(dash)
    session.commit()
    mocker.patch(f"{BASE}.is_feature_enabled", return_value=True)
    mocker.patch(
        "superset.daos.dashboard.DashboardDAO.get_by_id_or_slug", return_value=dash
    )
    return dash


@pytest.fixture
def as_user(users: list[Any]) -> Iterator[Any]:
    from superset.utils.core import override_user

    with override_user(users[0]):
        yield users[0]


def _create(name: str, data_mask: dict[str, Any], **kwargs: Any) -> Any:
    from superset.commands.dashboard.saved_view.create import (
        CreateDashboardSavedViewCommand,
    )

    return CreateDashboardSavedViewCommand(
        100, {"name": name, "data_mask": data_mask, **kwargs}
    ).run()


def test_create_keeps_only_native_filter_selections(dashboard: Any, as_user: Any):
    view = _create(
        "  EMEA  ",
        {
            FILTER_REGION: {
                **_select_mask(FILTER_REGION, "region", ["EMEA"]),
                "unexpected": 1,
            },
            "NATIVE_FILTER-gone": _select_mask("x", "x", ["y"]),
            "DIVIDER-1": {"filterState": {}},
            "CHART_CUSTOMIZATION-1": {"filterState": {"value": "x"}},
        },
    )

    assert view.name == "EMEA"
    assert view.user_id == as_user.id
    assert list(view.data_mask) == [FILTER_REGION]
    assert view.data_mask[FILTER_REGION] == {
        "id": FILTER_REGION,
        **_select_mask(FILTER_REGION, "region", ["EMEA"]),
    }
    assert view.filter_names == {FILTER_REGION: "Region"}


def test_create_rejects_duplicate_name_ignoring_case(dashboard: Any, as_user: Any):
    from superset.commands.dashboard.saved_view.exceptions import (
        DashboardSavedViewInvalidError,
    )

    _create("EMEA", {})
    with pytest.raises(DashboardSavedViewInvalidError) as excinfo:
        _create("emea", {})
    assert "name" in excinfo.value.normalized_messages()


def test_create_enforces_per_user_limit(
    dashboard: Any, as_user: Any, mocker: MockerFixture
):
    from superset.commands.dashboard.saved_view.exceptions import (
        DashboardSavedViewInvalidError,
    )

    mocker.patch(f"{BASE}.max_views_per_user", return_value=2)
    mocker.patch(
        "superset.commands.dashboard.saved_view.create.max_views_per_user",
        return_value=2,
    )
    _create("one", {})
    _create("two", {})
    with pytest.raises(DashboardSavedViewInvalidError):
        _create("three", {})


def test_default_is_unique_per_user_and_dashboard(
    dashboard: Any, as_user: Any, users: list[Any]
):
    from superset.commands.dashboard.saved_view.update import (
        UpdateDashboardSavedViewCommand,
    )
    from superset.daos.dashboard_saved_view import DashboardSavedViewDAO
    from superset.utils.core import override_user

    first = _create("first", {}, is_default=True)
    with override_user(users[1]):
        other_users_default = _create("mine", {}, is_default=True)
    second = _create("second", {}, is_default=True)

    def is_default(view_id: int) -> bool:
        view = DashboardSavedViewDAO.find_by_id(view_id)
        assert view is not None
        return bool(view.is_default)

    assert not is_default(first.id)
    assert is_default(second.id)
    assert is_default(other_users_default.id)

    UpdateDashboardSavedViewCommand(100, first.uuid, {"is_default": True}).run()
    default = DashboardSavedViewDAO.find_default_for_user(100, as_user.id)
    assert default is not None
    assert default.id == first.id
    UpdateDashboardSavedViewCommand(100, first.uuid, {"is_default": False}).run()
    assert DashboardSavedViewDAO.find_default_for_user(100, as_user.id) is None


def test_views_are_private_to_their_owner(
    dashboard: Any, as_user: Any, users: list[Any]
):
    from superset.commands.dashboard.saved_view.delete import (
        DeleteDashboardSavedViewCommand,
    )
    from superset.commands.dashboard.saved_view.exceptions import (
        DashboardSavedViewNotFoundError,
    )
    from superset.commands.dashboard.saved_view.resolve import (
        ListDashboardSavedViewsCommand,
        ResolveDashboardSavedViewCommand,
    )
    from superset.commands.dashboard.saved_view.update import (
        UpdateDashboardSavedViewCommand,
    )
    from superset.utils.core import override_user

    view = _create("EMEA", {})
    with override_user(users[1]):
        assert ListDashboardSavedViewsCommand(100).run()[1] == []
        with pytest.raises(DashboardSavedViewNotFoundError):
            UpdateDashboardSavedViewCommand(100, view.uuid, {"name": "x"}).run()
        with pytest.raises(DashboardSavedViewNotFoundError):
            DeleteDashboardSavedViewCommand(100, view.uuid).run()
        with pytest.raises(DashboardSavedViewNotFoundError):
            ResolveDashboardSavedViewCommand(100, view.uuid).run()
    assert [v.name for v in ListDashboardSavedViewsCommand(100).run()[1]] == ["EMEA"]


def test_update_and_delete(dashboard: Any, as_user: Any):
    from superset.commands.dashboard.saved_view.delete import (
        DeleteDashboardSavedViewCommand,
    )
    from superset.commands.dashboard.saved_view.resolve import (
        ListDashboardSavedViewsCommand,
    )
    from superset.commands.dashboard.saved_view.update import (
        UpdateDashboardSavedViewCommand,
    )

    view = _create("EMEA", {FILTER_REGION: _select_mask("", "region", ["EMEA"])})
    updated = UpdateDashboardSavedViewCommand(
        100,
        view.uuid,
        {
            "name": "APAC",
            "data_mask": {FILTER_REGION: _select_mask("", "region", ["APAC"])},
        },
    ).run()
    assert updated.name == "APAC"
    assert updated.data_mask[FILTER_REGION]["filterState"]["value"] == ["APAC"]

    DeleteDashboardSavedViewCommand(100, view.uuid).run()
    assert ListDashboardSavedViewsCommand(100).run()[1] == []


def test_events_carry_ids_but_no_filter_values(
    dashboard: Any, as_user: Any, mocker: MockerFixture
):
    log = mocker.patch(f"{BASE}.event_logger.log_with_context")
    view = _create(
        "EMEA", {FILTER_REGION: _select_mask("", "region", ["EMEA"])}, is_default=True
    )

    actions = [call.kwargs["action"] for call in log.call_args_list]
    assert actions == ["dashboard_view_saved", "dashboard_view_default_set"]
    for call in log.call_args_list:
        assert call.kwargs["dashboard_id"] == 100
        assert call.kwargs["view_id"] == str(view.uuid)
        assert call.kwargs["include_request_data"] is False
        assert "EMEA" not in json.dumps(call.kwargs)


@pytest.mark.parametrize(
    "user",
    [
        None,
        MagicMock(is_anonymous=True),
    ],
)
def test_anonymous_users_cannot_own_views(dashboard: Any, user: Any):
    from flask import g

    from superset.commands.dashboard.saved_view.exceptions import (
        DashboardSavedViewForbiddenError,
    )

    g.user = user
    with pytest.raises(DashboardSavedViewForbiddenError):
        _create("EMEA", {})


def test_guest_users_cannot_own_views(
    dashboard: Any, as_user: Any, mocker: MockerFixture
):
    from superset.commands.dashboard.saved_view.exceptions import (
        DashboardSavedViewForbiddenError,
    )

    mocker.patch(f"{BASE}.security_manager.is_guest_user", return_value=True)
    with pytest.raises(DashboardSavedViewForbiddenError):
        _create("EMEA", {})


def test_disabled_feature_flag(dashboard: Any, as_user: Any, mocker: MockerFixture):
    from superset.commands.dashboard.saved_view.exceptions import (
        DashboardSavedViewDisabledError,
    )
    from superset.commands.dashboard.saved_view.resolve import (
        ListDashboardSavedViewsCommand,
    )

    mocker.patch(f"{BASE}.is_feature_enabled", return_value=False)
    with pytest.raises(DashboardSavedViewDisabledError):
        ListDashboardSavedViewsCommand(100).run()


def _mock_column_values(
    mocker: MockerFixture, values: dict[str, list[Any]], limit: int = 1000
) -> MagicMock:
    dataset = MagicMock(normalize_columns=False)
    dataset.get_column.side_effect = lambda name: MagicMock(is_string=True)
    mocker.patch("superset.daos.dataset.DatasetDAO.find_by_id", return_value=dataset)
    mocker.patch(f"{RESOLVE}.apply_max_row_limit", return_value=limit)

    def column_values(_dataset: Any, *, column_name: str, search: Any, **_: Any):
        found = values[column_name]
        if search is not None:
            found = [value for value in found if search.lower() in value.lower()]
        return found[:limit], False

    return mocker.patch(
        "superset.datasource.api.get_cached_column_values",
        side_effect=column_values,
    )


def test_resolve_skips_removed_filters_and_missing_values(
    dashboard: Any, as_user: Any, session: Session, mocker: MockerFixture
):
    from superset.commands.dashboard.saved_view.resolve import (
        ResolveDashboardSavedViewCommand,
    )

    view = _create(
        "Mixed",
        {
            FILTER_REGION: _select_mask("", "region", ["EMEA", "Atlantis"]),
            FILTER_QUARTER: _select_mask("", "quarter", ["Q9"]),
        },
    )
    # The quarter filter is removed from the dashboard after the view is saved.
    dashboard.json_metadata = json.dumps(
        {
            "native_filter_configuration": [
                _select_filter(FILTER_REGION, "Area", "region"),
            ]
        }
    )
    session.commit()
    _mock_column_values(mocker, {"region": ["APAC", "EMEA"]})

    resolved = ResolveDashboardSavedViewCommand(100, view.uuid).run()

    assert resolved is not None
    region = resolved.data_mask[FILTER_REGION]
    assert region["filterState"] == {"value": ["EMEA"]}
    assert region["extraFormData"]["filters"][0]["val"] == ["EMEA"]
    assert list(resolved.data_mask) == [FILTER_REGION]
    assert resolved.skipped == [
        {
            "filter_id": FILTER_REGION,
            "filter_name": "Area",
            "reason": "values_missing",
            "values": ["Atlantis"],
        },
        {
            "filter_id": FILTER_QUARTER,
            "filter_name": "Quarter",
            "reason": "filter_removed",
            "values": [],
        },
    ]


def test_resolve_ignores_removed_filters_the_view_left_empty(
    dashboard: Any, as_user: Any, session: Session
):
    from superset.commands.dashboard.saved_view.resolve import (
        ResolveDashboardSavedViewCommand,
    )

    empty = {"extraFormData": {}, "filterState": {"value": None}, "ownState": {}}
    view = _create("Empty quarter", {FILTER_QUARTER: empty})
    dashboard.json_metadata = json.dumps(
        {
            "native_filter_configuration": [
                _select_filter(FILTER_REGION, "Region", "region"),
            ]
        }
    )
    session.commit()

    resolved = ResolveDashboardSavedViewCommand(100, view.uuid).run()

    assert resolved is not None
    assert resolved.skipped == []
    assert resolved.data_mask == {}


def test_resolve_clears_filter_without_substituting_dashboard_default(
    dashboard: Any, as_user: Any, mocker: MockerFixture
):
    from superset.commands.dashboard.saved_view.resolve import (
        ResolveDashboardSavedViewCommand,
    )

    metadata = json.loads(dashboard.json_metadata)
    metadata["native_filter_configuration"][0]["defaultDataMask"] = _select_mask(
        FILTER_REGION, "region", ["EMEA"]
    )
    dashboard.json_metadata = json.dumps(metadata)
    view = _create("Gone", {FILTER_REGION: _select_mask("", "region", ["Atlantis"])})
    _mock_column_values(mocker, {"region": ["APAC", "EMEA"]})

    resolved = ResolveDashboardSavedViewCommand(100, view.uuid).run()

    assert resolved is not None
    assert resolved.data_mask[FILTER_REGION] == {
        "id": FILTER_REGION,
        "extraFormData": {},
        "filterState": {"value": []},
        "ownState": {},
    }
    assert [entry["reason"] for entry in resolved.skipped] == ["values_missing"]


def test_resolve_checks_numeric_select_values(
    dashboard: Any, as_user: Any, mocker: MockerFixture
):
    from superset.commands.dashboard.saved_view.resolve import (
        ResolveDashboardSavedViewCommand,
    )

    view = _create("Numbers", {FILTER_REGION: _select_mask("", "region", [1, 2])})
    _mock_column_values(mocker, {"region": [2, 3]})
    resolved = ResolveDashboardSavedViewCommand(100, view.uuid).run()

    assert resolved is not None
    assert resolved.data_mask[FILTER_REGION]["filterState"]["value"] == [2]
    assert resolved.skipped[0]["values"] == [1]


def test_resolve_searches_truncated_columns_before_reporting_a_value(
    dashboard: Any, as_user: Any, mocker: MockerFixture
):
    from superset.commands.dashboard.saved_view.resolve import (
        ResolveDashboardSavedViewCommand,
    )

    view = _create(
        "Long", {FILTER_REGION: _select_mask("", "region", ["Zulu", "Nowhere"])}
    )
    # Two values per page: the first page is truncated and holds neither value.
    column_values = _mock_column_values(
        mocker, {"region": ["Alpha", "Bravo", "Charlie", "Zulu"]}, limit=2
    )

    resolved = ResolveDashboardSavedViewCommand(100, view.uuid).run()

    assert resolved is not None
    assert resolved.data_mask[FILTER_REGION]["filterState"]["value"] == ["Zulu"]
    assert resolved.skipped[0]["values"] == ["Nowhere"]
    searches = [call.kwargs["search"] for call in column_values.call_args_list]
    assert searches == [None, "Zulu", "Nowhere"]


def test_resolve_keeps_values_it_cannot_check(
    dashboard: Any, as_user: Any, mocker: MockerFixture
):
    from superset.commands.dashboard.saved_view.resolve import (
        ResolveDashboardSavedViewCommand,
    )
    from superset.exceptions import SupersetSecurityException

    view = _create("EMEA", {FILTER_REGION: _select_mask("", "region", ["EMEA"])})
    dataset = MagicMock()
    dataset.raise_for_access.side_effect = SupersetSecurityException(MagicMock())
    mocker.patch("superset.daos.dataset.DatasetDAO.find_by_id", return_value=dataset)

    resolved = ResolveDashboardSavedViewCommand(100, view.uuid).run()

    dataset.raise_for_access.assert_called_once_with()
    dataset.get_column.assert_not_called()
    assert resolved is not None
    assert resolved.skipped == []
    assert resolved.data_mask[FILTER_REGION]["filterState"]["value"] == ["EMEA"]


def test_resolve_default_view(dashboard: Any, as_user: Any):
    from superset.commands.dashboard.saved_view.resolve import (
        ResolveDashboardSavedViewCommand,
    )

    assert ResolveDashboardSavedViewCommand(100, default=True).run() is None
    view = _create("EMEA", {}, is_default=True)
    resolved = ResolveDashboardSavedViewCommand(100, default=True).run()
    assert resolved is not None
    assert resolved.view.id == view.id


def test_views_are_deleted_with_their_dashboard_and_user(
    dashboard: Any, as_user: Any, users: list[Any], session: Session
):
    from sqlalchemy import text

    from superset.models.dashboard_saved_view import (
        DashboardSavedView,
        DashboardSavedViewDefault,
    )
    from superset.utils.core import override_user

    session.execute(text("PRAGMA foreign_keys=ON"))
    _create("EMEA", {}, is_default=True)
    with override_user(users[1]):
        _create("APAC", {}, is_default=True)

    assert session.query(DashboardSavedViewDefault).count() == 2
    session.delete(users[0])
    session.commit()
    assert [view.name for view in session.query(DashboardSavedView)] == ["APAC"]

    assert session.query(DashboardSavedViewDefault).count() == 1
    session.delete(dashboard)
    session.commit()
    assert session.query(DashboardSavedView).count() == 0
    assert session.query(DashboardSavedViewDefault).count() == 0


@pytest.mark.parametrize("operation", ["create", "update", "delete"])
def test_mutations_lock_owner_before_reading_views(
    dashboard: Any, as_user: Any, mocker: MockerFixture, operation: str
) -> None:
    from superset.commands.dashboard.saved_view.delete import (
        DeleteDashboardSavedViewCommand,
    )
    from superset.commands.dashboard.saved_view.update import (
        UpdateDashboardSavedViewCommand,
    )
    from superset.daos.dashboard_saved_view import DashboardSavedViewDAO

    view = _create("Existing", {})
    lock = mocker.spy(DashboardSavedViewDAO, "lock_user")
    reader = "name_exists" if operation == "create" else "find_one_for_user"
    original = getattr(DashboardSavedViewDAO, reader)

    def read_after_lock(*args: Any, **kwargs: Any) -> Any:
        lock.assert_called_once_with(as_user.id)
        return original(*args, **kwargs)

    mocker.patch.object(DashboardSavedViewDAO, reader, side_effect=read_after_lock)
    if operation == "create":
        _create("Second", {}, is_default=True)
    elif operation == "update":
        UpdateDashboardSavedViewCommand(100, view.uuid, {"is_default": True}).run()
    else:
        DeleteDashboardSavedViewCommand(100, view.uuid).run()


def test_owner_lock_uses_for_update(as_user: Any, session: Session) -> None:
    from sqlalchemy import event

    from superset.daos.dashboard_saved_view import DashboardSavedViewDAO

    statements: list[Any] = []

    def record(
        _conn: Any, clauseelement: Any, _multiparams: Any, _params: Any, _options: Any
    ) -> None:
        statements.append(clauseelement)

    engine = session.get_bind()
    user_id = as_user.id
    event.listen(engine, "before_execute", record)
    try:
        DashboardSavedViewDAO.lock_user(user_id)
    finally:
        event.remove(engine, "before_execute", record)
    assert len(statements) == 2
    assert statements[0].is_update
    assert statements[1]._for_update_arg is not None
    assert "ab_user.id" in str(statements[1])


@pytest.mark.parametrize(
    "operator", ["ilike_contains", "ilike_starts_with", "ilike_ends_with"]
)
def test_resolve_keeps_text_patterns_instead_of_checking_them_as_options(
    dashboard: Any, as_user: Any, mocker: MockerFixture, operator: str
) -> None:
    from superset.commands.dashboard.saved_view.resolve import (
        ResolveDashboardSavedViewCommand,
    )

    metadata = json.loads(dashboard.json_metadata)
    metadata["native_filter_configuration"][0]["controlValues"] = {
        "operatorType": operator
    }
    dashboard.json_metadata = json.dumps(metadata)
    mask = _select_mask("", "region", ["Euro"])
    mask["extraFormData"]["filters"] = [
        {"col": "region", "op": "ILIKE", "val": "%Euro%"}
    ]
    view = _create("Pattern", {FILTER_REGION: mask})
    read_values = _mock_column_values(mocker, {"region": ["Europe & Central Asia"]})
    resolved = ResolveDashboardSavedViewCommand(100, view.uuid).run()
    assert resolved is not None
    assert resolved.skipped == []
    assert resolved.data_mask[FILTER_REGION]["filterState"]["value"] == ["Euro"]
    read_values.assert_not_called()


def test_resolve_preserves_unsupported_column_types(
    dashboard: Any, as_user: Any, mocker: MockerFixture
) -> None:
    from superset.commands.dashboard.saved_view.resolve import (
        ResolveDashboardSavedViewCommand,
    )

    view = _create("Complex", {FILTER_REGION: _select_mask("", "region", ["tag"])})
    dataset = MagicMock(normalize_columns=False)
    dataset.get_column.return_value = MagicMock(
        is_string=False, is_numeric=False, is_boolean=False
    )
    mocker.patch("superset.daos.dataset.DatasetDAO.find_by_id", return_value=dataset)
    read_values = mocker.patch(
        "superset.datasource.api.get_cached_column_values",
        return_value=([["tag"]], False),
    )
    resolved = ResolveDashboardSavedViewCommand(100, view.uuid).run()
    assert resolved is not None
    assert resolved.skipped == []
    assert resolved.data_mask[FILTER_REGION]["filterState"]["value"] == ["tag"]
    read_values.assert_not_called()


@pytest.mark.parametrize("search", [False, True])
def test_resolve_refreshes_cached_missing_values(
    dashboard: Any, as_user: Any, mocker: MockerFixture, search: bool
) -> None:
    """A stale option page or narrowed search cannot prove a value missing."""
    from superset.commands.dashboard.saved_view.resolve import resolve_view

    values = ["NEW", "GONE"] if not search else ["NEW"]
    view = _create(
        "Selection", {FILTER_REGION: _select_mask(FILTER_REGION, "region", values)}
    )
    reader = _mock_column_values(
        mocker, {"region": ["APAC"]}, limit=1 if search else 1000
    )

    def read_values(
        _dataset: Any, *, search: str | None, force: bool = False, **kwargs: Any
    ) -> tuple[list[str], bool]:
        if search is not None:
            return (["NEW"] if force else [], not force)
        if force:
            return (
                ["APAC"]
                if search is None and kwargs["limit"] == 1
                else ["APAC", "NEW"],
                False,
            )
        return ["APAC"], True

    reader.side_effect = read_values
    result = resolve_view(dashboard, view, refresh_missing=True)
    assert result.data_mask[FILTER_REGION]["filterState"]["value"] == ["NEW"]
    assert [entry["values"] for entry in result.skipped] == (
        [] if search else [["GONE"]]
    )
    assert any(call.kwargs.get("force") for call in reader.call_args_list)


def test_resolve_background_check_does_not_bypass_the_cache(
    dashboard: Any, as_user: Any, mocker: MockerFixture
) -> None:
    """A default view checked on load never forces a fresh DISTINCT query.

    A value gone from the data never reaches the cache, so forcing on every
    load would query the datasource on every dashboard open.
    """
    from superset.commands.dashboard.saved_view.resolve import (
        ResolveDashboardSavedViewCommand,
    )

    view = _create(
        "Gone",
        {FILTER_REGION: _select_mask(FILTER_REGION, "region", ["GONE"])},
        is_default=True,
    )
    reader = _mock_column_values(mocker, {"region": ["APAC"]})
    reader.side_effect = None
    reader.return_value = (["APAC"], True)

    resolved = ResolveDashboardSavedViewCommand(100, view.uuid).run()

    assert resolved is not None
    assert [entry["values"] for entry in resolved.skipped] == [["GONE"]]
    reader.assert_called_once()
    assert not reader.call_args.kwargs.get("force")

    reader.reset_mock()
    ResolveDashboardSavedViewCommand(100, view.uuid, refresh_missing=True).run()
    assert [call.kwargs.get("force") for call in reader.call_args_list] == [
        False,
        True,
    ]


@pytest.mark.parametrize("cache_hit", [False, True])
def test_resolve_matches_decimal_column_values(
    dashboard: Any, as_user: Any, mocker: MockerFixture, cache_hit: bool
) -> None:
    """NUMERIC columns return Decimal; the view saved the JSON number."""
    from superset.commands.dashboard.saved_view.resolve import resolve_view

    view = _create(
        "Rates", {FILTER_REGION: _select_mask(FILTER_REGION, "region", [1.1, 2])}
    )
    reader = _mock_column_values(mocker, {"region": []})
    reader.side_effect = None
    reader.return_value = ([Decimal("1.1"), Decimal("2"), Decimal("3.5")], cache_hit)
    mocker.patch(
        "superset.daos.dataset.DatasetDAO.find_by_id",
        return_value=MagicMock(
            normalize_columns=False,
            get_column=MagicMock(
                return_value=MagicMock(is_string=False, is_numeric=True)
            ),
        ),
    )

    result = resolve_view(dashboard, view)

    assert result.skipped == []
    assert result.data_mask[FILTER_REGION]["filterState"]["value"] == [1.1, 2]
    reader.assert_called_once()


@pytest.mark.parametrize("duplicate", ["Été", "ÉTé", "été", "ÉTÉ", "STRASSE"])
def test_duplicate_non_ascii_name_is_case_insensitive(
    dashboard: Any, as_user: Any, duplicate: str
) -> None:
    """Names collide under Unicode case folding, whatever the database's lower()."""
    from superset.commands.dashboard.saved_view.exceptions import (
        DashboardSavedViewInvalidError,
    )

    _create("Straße" if duplicate == "STRASSE" else "Été", {})
    with pytest.raises(DashboardSavedViewInvalidError) as excinfo:
        _create(duplicate, {})
    assert "already have a view" in str(excinfo.value.normalized_messages())


def test_rename_to_case_folded_non_ascii_name_is_rejected(
    dashboard: Any, as_user: Any
) -> None:
    """Renames use the same Unicode-aware comparison, excluding the view itself."""
    from superset.commands.dashboard.saved_view.exceptions import (
        DashboardSavedViewInvalidError,
    )
    from superset.commands.dashboard.saved_view.update import (
        UpdateDashboardSavedViewCommand,
    )

    _create("Été", {})
    other = _create("Autre", {})
    with pytest.raises(DashboardSavedViewInvalidError):
        UpdateDashboardSavedViewCommand(100, other.uuid, {"name": "été"}).run()
    renamed = UpdateDashboardSavedViewCommand(100, other.uuid, {"name": "AUTRE"}).run()
    assert renamed.name == "AUTRE"


@pytest.mark.parametrize("oversized", [False, True])
def test_data_mask_validation_is_translated(
    dashboard: Any, mocker: MockerFixture, oversized: bool
) -> None:
    """Validation messages are passed through the translation function."""
    from superset.commands.dashboard.saved_view.base import build_view_state
    from superset.commands.dashboard.saved_view.exceptions import (
        DashboardSavedViewDataMaskValidationError,
    )

    translate = mocker.patch(
        f"{BASE}._", create=True, side_effect=lambda message: f"translated: {message}"
    )
    mask = (
        {FILTER_REGION: {"filterState": {"value": "x" * 600000}}} if oversized else []
    )
    with pytest.raises(DashboardSavedViewDataMaskValidationError, match="translated:"):
        build_view_state(dashboard, mask)
    translate.assert_called_once()


@pytest.mark.parametrize(
    "schema_name", ["DashboardSavedViewPostSchema", "DashboardSavedViewPutSchema"]
)
def test_blank_name_validation_is_lazy_translated(schema_name: str) -> None:
    """Schema validation messages resolve in the request's locale."""
    from flask_babel import LazyString

    from superset.dashboards.saved_views import schemas

    schema = getattr(schemas, schema_name)()
    assert isinstance(schema.fields["name"].validators[1].error, LazyString)


@pytest.mark.parametrize("cache_hit", [False, True])
def test_resolve_does_not_refresh_present_values(
    dashboard: Any, as_user: Any, mocker: MockerFixture, cache_hit: bool
) -> None:
    """An option already present needs no extra datasource query."""
    from superset.commands.dashboard.saved_view.resolve import resolve_view

    view = _create(
        "Selection", {FILTER_REGION: _select_mask(FILTER_REGION, "region", ["APAC"])}
    )
    reader = _mock_column_values(mocker, {"region": ["APAC"]})
    reader.return_value = (["APAC"], cache_hit)
    result = resolve_view(dashboard, view)
    assert result.skipped == []
    reader.assert_called_once()
    assert not reader.call_args.kwargs.get("force")


@pytest.mark.asyncio
async def test_clear_default_reads_after_user_lock(
    dashboard: Any, as_user: Any, mocker: MockerFixture
) -> None:
    """Clearing a default sees a default committed before acquiring the lock."""
    from importlib import import_module
    from importlib.util import module_from_spec, spec_from_file_location
    from unittest.mock import AsyncMock

    from superset.daos.dashboard_saved_view import DashboardSavedViewDAO
    from superset.mcp_service.dashboard.schemas import SetMyDefaultSavedViewRequest

    # Load only the tool body: worker/auth lifecycle is covered by MCP tests,
    # while this test keeps the command on the fixture's database session.
    mocker.patch("superset_core.mcp.decorators.tool", return_value=lambda fn: fn)
    source_module = import_module(
        "superset.mcp_service.dashboard.tool.set_my_default_saved_view"
    )
    spec = spec_from_file_location(
        "saved_view_default_tool_test", source_module.__file__
    )
    assert spec is not None
    assert spec.loader is not None
    tool_module = module_from_spec(spec)
    spec.loader.exec_module(tool_module)

    previous = _create("Previous", {}, is_default=True)
    newer = _create("Newer", {})
    lock_user = DashboardSavedViewDAO.lock_user

    def replace_default(user_id: int) -> None:
        lock_user(user_id)
        DashboardSavedViewDAO.set_default(newer)

    mocker.patch.object(DashboardSavedViewDAO, "lock_user", side_effect=replace_default)
    ctx = MagicMock()
    ctx.info = AsyncMock()
    result = await tool_module.set_my_default_saved_view(
        SetMyDefaultSavedViewRequest(dashboard_id=100), ctx
    )
    assert result.error is None
    assert result.dashboard_id == 100
    assert not previous.is_default
    assert not newer.is_default


def test_sqlite_user_lock_blocks_other_writers(
    tmp_path: Any, mocker: MockerFixture
) -> None:
    """SQLite must acquire its writer lock, not silently ignore FOR UPDATE."""
    from sqlalchemy import create_engine, text
    from sqlalchemy.exc import OperationalError
    from sqlalchemy.orm import Session as RealSession

    from superset.daos.dashboard_saved_view import DashboardSavedViewDAO

    engine = create_engine(
        f"sqlite:///{tmp_path / 'views.db'}", connect_args={"timeout": 0.01}
    )
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE ab_user (id INTEGER PRIMARY KEY)"))
        conn.execute(text("INSERT INTO ab_user (id) VALUES (1)"))
    try:
        with RealSession(engine) as session:
            mocker.patch("superset.daos.dashboard_saved_view.db.session", session)
            DashboardSavedViewDAO.lock_user(1)
            with engine.connect() as competing:
                with pytest.raises(OperationalError, match="locked"):
                    competing.execute(text("UPDATE ab_user SET id = id WHERE id = 1"))
            session.rollback()
        with engine.begin() as conn:
            conn.execute(text("UPDATE ab_user SET id = id WHERE id = 1"))
    finally:
        engine.dispose()


def test_clear_default_preserves_other_owners_and_dashboards(
    dashboard: Any, as_user: Any, users: list[Any], session: Session
) -> None:
    """Clearing one personal default cannot change another owner's preference."""
    from superset.commands.dashboard.saved_view.clear_default import (
        ClearDashboardSavedViewDefaultCommand,
    )
    from superset.models.dashboard import Dashboard
    from superset.models.dashboard_saved_view import DashboardSavedView
    from superset.utils.core import override_user

    mine = _create("Mine", {}, is_default=True)
    with override_user(users[1]):
        other_owner = _create("Other owner", {}, is_default=True)
    other_dashboard = Dashboard(id=101, dashboard_title="Other", published=True)
    session.add(other_dashboard)
    session.flush()
    other_view = DashboardSavedView(
        dashboard_id=101,
        user_id=as_user.id,
        name="Other dashboard",
        json_state="{}",
    )
    session.add(other_view)
    from superset.daos.dashboard_saved_view import DashboardSavedViewDAO

    DashboardSavedViewDAO.set_default(other_view)
    session.commit()
    ClearDashboardSavedViewDefaultCommand(100).run()
    assert not mine.is_default
    assert other_owner.is_default
    assert other_view.is_default


def test_default_pointer_moves_without_mutating_saved_views(
    dashboard: Any, as_user: Any, session: Session
) -> None:
    """The response flag is computed from one pointer, never a stored view flag."""
    from superset.commands.dashboard.saved_view.update import (
        UpdateDashboardSavedViewCommand,
    )
    from superset.dashboards.saved_views.schemas import serialize_view
    from superset.mcp_service.dashboard.saved_views import view_info
    from superset.models.dashboard_saved_view import (
        DashboardSavedView,
        DashboardSavedViewDefault,
    )

    assert "is_default" not in DashboardSavedView.__table__.columns
    first = _create("First", {}, is_default=True)
    second = _create("Second", {})
    pointer_uuid = session.query(DashboardSavedViewDefault).one().uuid
    original_changed_on = first.changed_on
    UpdateDashboardSavedViewCommand(100, second.uuid, {"is_default": True}).run()
    pointer = session.query(DashboardSavedViewDefault).one()
    assert pointer.uuid == pointer_uuid
    assert pointer.saved_view_id == second.id
    assert not serialize_view(first)["is_default"]
    assert serialize_view(second)["is_default"]
    assert not view_info(first, {}).is_default
    assert view_info(second, {}).is_default
    assert first.changed_on == original_changed_on
    # Updating or un-starring a different view must not clear this preference.
    UpdateDashboardSavedViewCommand(
        100, first.uuid, {"name": "Renamed", "is_default": False}
    ).run()
    assert session.query(DashboardSavedViewDefault).one().saved_view_id == second.id
    assert second.is_default


def test_default_pointer_unique_user_dashboard_constraint(
    dashboard: Any, as_user: Any, session: Session
) -> None:
    """The database rejects two defaults even if application code is bypassed."""
    from sqlalchemy.exc import IntegrityError

    from superset.models.dashboard_saved_view import DashboardSavedViewDefault

    first = _create("First", {}, is_default=True)
    second = _create("Second", {})
    with session.begin_nested() as nested:
        session.add(
            DashboardSavedViewDefault(
                user_id=as_user.id, dashboard_id=100, saved_view_id=second.id
            )
        )
        with pytest.raises(IntegrityError):
            session.flush()
        nested.rollback()
    assert session.query(DashboardSavedViewDefault).one().saved_view_id == first.id


def test_deleting_default_view_cascades_pointer_without_promoting_another(
    dashboard: Any, as_user: Any, session: Session
) -> None:
    """A database-level view deletion clears only its associated preference."""
    from sqlalchemy import delete, text

    from superset.daos.dashboard_saved_view import DashboardSavedViewDAO
    from superset.models.dashboard_saved_view import (
        DashboardSavedView,
        DashboardSavedViewDefault,
    )

    session.execute(text("PRAGMA foreign_keys=ON"))
    first = _create("First", {}, is_default=True)
    second = _create("Second", {})
    session.execute(delete(DashboardSavedView).where(DashboardSavedView.id == first.id))
    session.commit()
    assert session.query(DashboardSavedViewDefault).count() == 0
    assert DashboardSavedViewDAO.find_default_for_user(100, as_user.id) is None
    assert not second.is_default


def test_view_row_does_not_store_default_flag() -> None:
    """A personal preference is not a mutable attribute of the saved view row."""
    from superset.models.dashboard_saved_view import DashboardSavedView

    assert "is_default" not in DashboardSavedView.__table__.columns


def test_dashboard_purge_removes_default_pointers_before_saved_views(
    dashboard: Any, as_user: Any, session: Session
) -> None:
    """Explicit purge cleanup owns preferences without relying on FK enforcement."""
    from flask_appbuilder.security.sqla.models import User

    from superset.commands.deletion_retention.purge_policy import (
        delete_owned_children,
        get_purge_policy,
    )
    from superset.models.dashboard import Dashboard
    from superset.models.dashboard_saved_view import (
        DashboardSavedView,
        DashboardSavedViewDefault,
    )

    _create("First", {}, is_default=True)
    delete_owned_children(session, get_purge_policy(Dashboard), dashboard.id)
    session.commit()
    assert session.query(DashboardSavedViewDefault).count() == 0
    assert session.query(DashboardSavedView).count() == 0
    assert session.get(User, as_user.id) is not None


def test_resolve_preserves_values_outside_column_window(
    dashboard: Any, as_user: Any, mocker: MockerFixture
) -> None:
    """A short time-limited list cannot prove an older selection is gone."""
    from superset.commands.dashboard.saved_view.resolve import resolve_view

    view = _create("Prior", {FILTER_REGION: _select_mask("", "region", ["EMEA"])})
    reader = _mock_column_values(mocker, {"region": ["APAC"]})
    window = mocker.patch("superset.time_range_limits.enforcement.column_values_window")
    result = resolve_view(dashboard, view)

    assert result.skipped == []
    assert result.data_mask[FILTER_REGION]["filterState"]["value"] == ["EMEA"]
    assert reader.called
    for call in reader.call_args_list:
        assert call.kwargs["time_window"] == window.return_value
