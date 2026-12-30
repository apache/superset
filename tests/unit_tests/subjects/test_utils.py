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
from contextlib import contextmanager
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from flask import g, has_request_context
from flask_appbuilder.security.sqla.models import Role
from sqlalchemy import event
from sqlalchemy.orm.session import Session

from superset.commands.utils import (
    compute_subject_list,
    compute_subjects,
    populate_subject_list,
    populate_subjects,
)
from superset.security.guest_token import GuestUser
from superset.subjects.exceptions import (
    SubjectsNotFoundValidationError,
    ViewersDisabledValidationError,
)
from superset.subjects.models import Subject
from superset.subjects.types import SubjectType
from superset.subjects.utils import (
    get_current_user_subject_ids,
    get_default_viewers_for_groups,
    get_guest_subject_ids,
    get_or_create_group_subject,
    get_or_create_role_subject,
    get_user_group_subjects,
    get_user_subject_ids,
    get_user_subject_ids_subquery,
)
from superset.utils.core import override_user
from tests.unit_tests.conftest import with_feature_flags


def _make_subject(
    id_: int,
    type_: SubjectType = SubjectType.USER,
    user: MagicMock | None = None,
) -> Subject:
    s = Subject()
    s.id = id_
    s.type = type_
    s.user = user
    return s


def _mock_sm(*, is_admin: bool = False) -> MagicMock:
    sm = MagicMock()
    sm.is_admin = MagicMock(return_value=is_admin)
    return sm


def test_get_user_subject_ids_subquery_includes_group_roles(app_context):
    """User subjects include roles inherited through group membership."""
    query = get_user_subject_ids_subquery(7)
    sql = str(query.compile(compile_kwargs={"literal_binds": True}))

    assert "ab_group_role" in sql
    assert "ab_user_group" in sql


def test_get_current_user_subject_ids_guest_user(app_context):
    """Guest users resolve subject IDs from their embedded roles."""
    from flask import g

    role_subjects = [
        _make_subject(10, SubjectType.ROLE),
        _make_subject(20, SubjectType.ROLE),
    ]
    guest_user = MagicMock()
    guest_user.is_guest_user = True
    guest_user.roles = [1, 2]
    g.user = guest_user

    with (
        patch(
            "superset.subjects.utils.subjects_from_roles",
            return_value=role_subjects,
        ) as mock_subjects_from_roles,
        patch("superset.utils.core.get_user_id") as mock_get_user_id,
    ):
        assert get_current_user_subject_ids() == [10, 20]

    mock_subjects_from_roles.assert_called_once_with([1, 2])
    mock_get_user_id.assert_not_called()


# --------------------------------------------------------------------------
# get_or_create_role_subject
# --------------------------------------------------------------------------


@patch("superset.subjects.utils.get_role_subject")
def test_get_or_create_role_subject_returns_existing(
    mock_get_role_subject: MagicMock,
) -> None:
    """An already-synced role resolves to its Subject with no sync."""
    existing = _make_subject(10, SubjectType.ROLE)
    mock_get_role_subject.return_value = existing

    assert get_or_create_role_subject(5) is existing
    mock_get_role_subject.assert_called_once_with(5)


def test_get_or_create_role_subject_syncs_unsynced_role() -> None:
    """A role that exists but has no Subject row yet is synced on demand
    rather than treated as nonexistent."""
    created = _make_subject(11, SubjectType.ROLE)
    role = MagicMock()
    role.id = 5

    with (
        patch(
            "superset.subjects.utils.get_role_subject",
            side_effect=[None, created],
        ) as mock_get_role_subject,
        patch("superset.subjects.utils.db") as mock_db,
        patch("superset.subjects.sync.sync_role_subject") as mock_sync,
    ):
        mock_db.session.get.return_value = role

        assert get_or_create_role_subject(5) is created

    mock_sync.assert_called_once_with(role)
    mock_db.session.flush.assert_called_once()
    assert mock_get_role_subject.call_count == 2


def test_get_or_create_role_subject_missing_role_returns_none() -> None:
    """A role ID with no matching role at all resolves to None."""
    with (
        patch("superset.subjects.utils.get_role_subject", return_value=None),
        patch("superset.subjects.utils.db") as mock_db,
        patch("superset.subjects.sync.sync_role_subject") as mock_sync,
    ):
        mock_db.session.get.return_value = None

        assert get_or_create_role_subject(999) is None

    mock_sync.assert_not_called()


# --------------------------------------------------------------------------
# get_or_create_group_subject / get_user_group_subjects backfill
# --------------------------------------------------------------------------


@patch("superset.subjects.utils.get_group_subject")
def test_get_or_create_group_subject_returns_existing(
    mock_get_group_subject: MagicMock,
) -> None:
    """An already-synced group resolves to its Subject with no sync."""
    existing = _make_subject(10, SubjectType.GROUP)
    mock_get_group_subject.return_value = existing

    assert get_or_create_group_subject(5) is existing
    mock_get_group_subject.assert_called_once_with(5)


def test_get_or_create_group_subject_syncs_unsynced_group() -> None:
    """A group that exists but has no Subject row yet is synced on demand
    rather than treated as nonexistent."""
    created = _make_subject(11, SubjectType.GROUP)
    group = MagicMock()
    group.id = 5

    with (
        patch(
            "superset.subjects.utils.get_group_subject",
            side_effect=[None, created],
        ) as mock_get_group_subject,
        patch("superset.subjects.utils.db") as mock_db,
        patch("superset.subjects.sync.sync_group_subject") as mock_sync,
    ):
        mock_db.session.get.return_value = group

        assert get_or_create_group_subject(5) is created

    mock_sync.assert_called_once_with(group)
    # The insert is wrapped in a SAVEPOINT so a concurrent conflict can't
    # poison the surrounding transaction.
    mock_db.session.begin_nested.assert_called_once()
    assert mock_get_group_subject.call_count == 2


def test_get_or_create_group_subject_handles_concurrent_insert() -> None:
    """A concurrent backfill (IntegrityError in the savepoint) is swallowed and
    the row the other request wrote is reloaded, keeping the transaction usable."""
    from sqlalchemy.exc import IntegrityError

    winner = _make_subject(12, SubjectType.GROUP)
    group = MagicMock()
    group.id = 7

    with (
        patch(
            "superset.subjects.utils.get_group_subject",
            side_effect=[None, winner],
        ) as mock_get_group_subject,
        patch("superset.subjects.utils.db") as mock_db,
        patch(
            "superset.subjects.sync.sync_group_subject",
            side_effect=IntegrityError("duplicate group_id", None, Exception()),
        ) as mock_sync,
    ):
        mock_db.session.get.return_value = group
        # The mocked savepoint must not suppress the error raised inside its body.
        mock_db.session.begin_nested.return_value.__exit__.return_value = False

        assert get_or_create_group_subject(7) is winner

    # The insert (via ``sync``) ran and conflicted; the reload returns the winner.
    mock_sync.assert_called_once_with(group)
    assert mock_get_group_subject.call_count == 2


def test_get_or_create_group_subject_reraises_unrelated_integrity_error() -> None:
    """An IntegrityError that left no matching row isn't the expected unique-key
    race, so it propagates instead of silently dropping the group."""
    from sqlalchemy.exc import IntegrityError

    group = MagicMock()
    group.id = 7

    with (
        patch("superset.subjects.utils.get_group_subject", return_value=None),
        patch("superset.subjects.utils.db") as mock_db,
        patch(
            "superset.subjects.sync.sync_group_subject",
            side_effect=IntegrityError("unrelated failure", None, Exception()),
        ) as mock_sync,
    ):
        mock_db.session.get.return_value = group
        mock_db.session.begin_nested.return_value.__exit__.return_value = False

        with pytest.raises(IntegrityError):
            get_or_create_group_subject(7)

    mock_sync.assert_called_once_with(group)


def test_get_or_create_group_subject_missing_group_returns_none() -> None:
    """A group ID with no matching group at all resolves to None."""
    with (
        patch("superset.subjects.utils.get_group_subject", return_value=None),
        patch("superset.subjects.utils.db") as mock_db,
        patch("superset.subjects.sync.sync_group_subject") as mock_sync,
    ):
        mock_db.session.get.return_value = None

        assert get_or_create_group_subject(999) is None

    mock_sync.assert_not_called()


def test_get_user_group_subjects_backfills_missing_group(app_context) -> None:
    """A group the user belongs to but which has no Subject row is backfilled,
    not skipped: a partial viewer set would silently lock out its members."""
    synced = _make_subject(10, SubjectType.GROUP)
    synced.group_id = 1
    backfilled = _make_subject(11, SubjectType.GROUP)
    backfilled.group_id = 2

    with (
        patch("superset.subjects.utils.db") as mock_db,
        patch(
            "superset.subjects.utils.get_or_create_group_subject",
            return_value=backfilled,
        ) as mock_get_or_create,
    ):
        mock_db.session.query.return_value.filter.return_value.all.return_value = [
            synced
        ]
        # The user belongs to groups 1 (synced) and 2 (missing a Subject row).
        mock_db.session.execute.return_value = [(1,), (2,)]

        result = get_user_group_subjects(5)

    assert result == [synced, backfilled]
    mock_get_or_create.assert_called_once_with(2)


def test_get_default_viewers_for_groups_discards_partial_result(app_context) -> None:
    """If any group lacks a Subject row, return [] so the datasource fallback
    stays intact rather than a partial viewer set that locks its members out."""
    g1 = MagicMock()
    g1.id = 1
    g2 = MagicMock()
    g2.id = 2
    subject_for_g1 = _make_subject(10, SubjectType.GROUP)
    subject_for_g1.group_id = 1

    with (
        patch(
            "superset.subjects.utils._assigns_creator_groups_as_viewers",
            return_value=True,
        ),
        patch(
            "superset.subjects.utils.subjects_from_groups",
            return_value=[subject_for_g1],
        ),
    ):
        assert get_default_viewers_for_groups([g1, g2]) == []


def test_get_default_viewers_for_groups_applies_when_all_resolve(app_context) -> None:
    """When every group resolves to a Subject, all are returned as viewers."""
    g1 = MagicMock()
    g1.id = 1
    g2 = MagicMock()
    g2.id = 2
    s1 = _make_subject(10, SubjectType.GROUP)
    s1.group_id = 1
    s2 = _make_subject(11, SubjectType.GROUP)
    s2.group_id = 2

    with (
        patch(
            "superset.subjects.utils._assigns_creator_groups_as_viewers",
            return_value=True,
        ),
        patch(
            "superset.subjects.utils.subjects_from_groups",
            return_value=[s1, s2],
        ),
    ):
        assert get_default_viewers_for_groups([g1, g2]) == [s1, s2]


# --------------------------------------------------------------------------
# populate_subject_list
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "subject_ids,default_to_user,user_subject_exists,expected_count",
    [
        ([], True, True, 1),  # empty + default → user's subject
        (None, True, True, 1),  # None + default → user's subject
        ([], True, False, 0),  # empty + default but no subject → empty
    ],
)
@patch("superset.commands.utils.get_user_subject")
@patch("superset.commands.utils.get_user_id")
def test_populate_subject_list_defaults(
    mock_user_id,
    mock_get_user_subject,
    subject_ids,
    default_to_user,
    user_subject_exists,
    expected_count,
):
    """Default-to-user behavior with various combinations of input."""
    mock_user_id.return_value = 1
    mock_get_user_subject.return_value = (
        _make_subject(10) if user_subject_exists else None
    )

    result = populate_subject_list(subject_ids, default_to_user=default_to_user)
    assert len(result) == expected_count


@patch("superset.commands.utils.get_subject")
@patch("superset.commands.utils.security_manager", new_callable=lambda: _mock_sm)
@patch("superset.commands.utils.get_user_id")
def test_populate_subject_list_admin_vs_non_admin(
    mock_user_id,
    mock_sm,
    mock_get_subject,
):
    """Admin can set arbitrary subjects; non-admin without lockout behaves
    the same when they're not removing themselves."""
    subject_a = _make_subject(20)
    mock_user_id.return_value = 1
    mock_get_subject.return_value = subject_a

    # Admin: only the requested subject
    mock_sm.is_admin = MagicMock(return_value=True)
    result = populate_subject_list([20], default_to_user=False)
    assert result == [subject_a]

    # Non-admin without lockout: same result (no prepend)
    mock_sm.is_admin = MagicMock(return_value=False)
    result = populate_subject_list([20], default_to_user=False, ensure_no_lockout=False)
    assert result == [subject_a]

    # Admin with empty list
    mock_sm.is_admin = MagicMock(return_value=True)
    result = populate_subject_list([], default_to_user=False)
    assert result == []


@patch("superset.commands.utils.get_subject")
@patch("superset.commands.utils.get_user_subject_ids")
@patch("superset.commands.utils.get_user_subject")
@patch("superset.commands.utils.security_manager", new_callable=lambda: _mock_sm)
@patch("superset.commands.utils.get_user_id")
def test_populate_subject_list_lockout_prevention(
    mock_user_id,
    mock_sm,
    mock_get_user_subject,
    mock_get_user_subject_ids,
    mock_get_subject,
):
    """Non-admins cannot remove themselves when ensure_no_lockout is True."""
    user_subject = _make_subject(10)
    other_subject = _make_subject(20)
    mock_user_id.return_value = 1
    mock_sm.is_admin = MagicMock(return_value=False)
    mock_get_user_subject.return_value = user_subject
    mock_get_user_subject_ids.return_value = [10]
    mock_get_subject.return_value = other_subject

    result = populate_subject_list(
        [20],
        default_to_user=False,
        ensure_no_lockout=True,
    )
    # user_subject prepended because 10 not in [20]
    assert len(result) == 2
    assert result[0] == user_subject
    assert result[1] == other_subject


def test_populate_subject_list_extra_editors_resolver_skips_lockout_prevention():
    user_subject = _make_subject(10)
    other_subject = _make_subject(20)
    mock_sm = _mock_sm(is_admin=False)

    with (
        patch("superset.commands.utils.get_user_id", return_value=1),
        patch("superset.commands.utils.security_manager", mock_sm),
        patch("superset.commands.utils.get_user_subject", return_value=user_subject),
        patch("superset.commands.utils.get_user_subject_ids", return_value=[10]),
        patch("superset.commands.utils.get_subject", return_value=other_subject),
        patch(
            "superset.commands.utils._has_extra_editors_resolver",
            return_value=True,
        ),
    ):
        result = populate_subject_list(
            [20],
            default_to_user=False,
            ensure_no_lockout=True,
        )

    assert result == [other_subject]


def test_populate_subject_list_extra_editors_resolver_keeps_default_to_user():
    user_subject = _make_subject(10)

    with (
        patch("superset.commands.utils.get_user_id", return_value=1),
        patch("superset.commands.utils.get_user_subject", return_value=user_subject),
        patch(
            "superset.commands.utils._has_extra_editors_resolver",
            return_value=True,
        ),
    ):
        result = populate_subject_list([], default_to_user=True)

    assert result == [user_subject]


@patch("superset.commands.utils.get_subject")
@patch("superset.commands.utils.security_manager", new_callable=lambda: _mock_sm)
@patch("superset.commands.utils.get_user_id")
def test_populate_subject_list_not_found(mock_user_id, mock_sm, mock_get_subject):
    """Raises SubjectsNotFoundValidationError when a subject ID doesn't exist."""
    mock_user_id.return_value = 1
    mock_sm.is_admin = MagicMock(return_value=True)
    mock_get_subject.return_value = None

    with pytest.raises(SubjectsNotFoundValidationError):
        populate_subject_list([999], default_to_user=False)


# --------------------------------------------------------------------------
# compute_subject_list
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "current_ids,new_ids,expected_call_ids",
    [
        ([1, 2], [3, 4], [3, 4]),  # new replaces current
        ([1, 2], None, [1, 2]),  # None preserves current
        ([1, 2], [], []),  # empty clears
        (None, [3, 4], [3, 4]),  # None current + new ids
    ],
    ids=["replace", "preserve", "clear", "none-current"],
)
@patch("superset.commands.utils.populate_subject_list")
def test_compute_subject_list(mock_populate, current_ids, new_ids, expected_call_ids):
    """Delegates to populate_subject_list with the right IDs."""
    current = [_make_subject(i) for i in current_ids] if current_ids else current_ids
    compute_subject_list(current, new_ids)
    mock_populate.assert_called_once_with(
        expected_call_ids,
        default_to_user=False,
        ensure_no_lockout=False,
        field_name="subjects",
    )


# --------------------------------------------------------------------------
# populate_subjects / compute_subjects (consolidated helpers)
# --------------------------------------------------------------------------


@patch("superset.commands.utils.is_feature_enabled", return_value=True)
@patch("superset.commands.utils.populate_subject_list")
def test_populate_subjects_all_variants(mock_populate, mock_flag):
    """Editors + viewers; editors only; include_viewers=False."""
    editor_s = [_make_subject(1)]
    viewer_s = [_make_subject(2)]

    # Both editors and viewers
    mock_populate.side_effect = [editor_s, viewer_s]
    props: dict = {"editors": [1], "viewers": [2]}
    populate_subjects(props, exceptions := [])
    assert props["editors"] == editor_s
    assert props["viewers"] == viewer_s
    mock_populate.assert_any_call(
        [1],
        default_to_user=True,
        ensure_no_lockout=True,
        field_name="editors",
    )
    mock_populate.assert_any_call(
        [2],
        default_to_user=False,
        field_name="viewers",
    )
    assert not exceptions

    # Viewers absent from payload → not populated
    mock_populate.reset_mock(side_effect=True)
    mock_populate.return_value = editor_s
    props2: dict = {"editors": [1]}
    populate_subjects(props2, exceptions := [])
    assert "viewers" not in props2
    mock_populate.assert_called_once_with(
        [1],
        default_to_user=True,
        ensure_no_lockout=True,
        field_name="editors",
    )

    # include_viewers=False → viewers key untouched
    mock_populate.reset_mock(side_effect=True)
    mock_populate.return_value = editor_s
    props3: dict = {"editors": [1], "viewers": [2]}
    populate_subjects(props3, exceptions := [], include_viewers=False)
    assert props3["viewers"] == [2]  # unchanged raw IDs
    mock_populate.assert_called_once_with(
        [1],
        default_to_user=True,
        ensure_no_lockout=True,
        field_name="editors",
    )


@patch("superset.commands.utils.is_feature_enabled", return_value=True)
@patch("superset.commands.utils.compute_subject_list")
def test_compute_subjects_all_variants(mock_compute, mock_flag):
    """Editors + viewers; no viewers attr; include_viewers=False."""
    model = MagicMock()
    model.editors = [_make_subject(1)]
    model.viewers = [_make_subject(2)]

    # Both editors and viewers
    mock_compute.side_effect = [[_make_subject(10)], [_make_subject(20)]]
    props: dict = {"editors": [10], "viewers": [20]}
    compute_subjects(model, props, exceptions := [])
    assert mock_compute.call_count == 2
    mock_compute.assert_any_call(
        model.editors,
        [10],
        ensure_no_lockout=True,
        field_name="editors",
    )
    mock_compute.assert_any_call(model.viewers, [20], field_name="viewers")
    assert not exceptions

    # Model without viewers attr → only editors
    mock_compute.reset_mock(side_effect=True)
    mock_compute.return_value = [_make_subject(10)]
    model_no_viewers = MagicMock(spec=["editors"])
    model_no_viewers.editors = [_make_subject(1)]
    compute_subjects(model_no_viewers, {"editors": [10]}, exceptions := [])
    mock_compute.assert_called_once_with(
        model_no_viewers.editors,
        [10],
        ensure_no_lockout=True,
        field_name="editors",
    )

    # include_viewers=False → skip viewers
    mock_compute.reset_mock(side_effect=True)
    mock_compute.return_value = [_make_subject(10)]
    compute_subjects(model, {"editors": [10]}, exceptions := [], include_viewers=False)
    mock_compute.assert_called_once_with(
        model.editors,
        [10],
        ensure_no_lockout=True,
        field_name="editors",
    )


def test_get_user_subject_ids_memoises_within_a_request(app) -> None:
    """The subject lookup runs once per user per request, not once per check."""
    with patch(
        "superset.subjects.utils._query_user_subject_ids", return_value=[7, 8]
    ) as query:
        with app.test_request_context("/"):
            assert get_user_subject_ids(1) == [7, 8]
            assert get_user_subject_ids(1) == [7, 8]
            assert query.call_count == 1

            # A different principal is a different cache entry.
            get_user_subject_ids(2)
            assert query.call_count == 2


def test_get_user_subject_ids_cache_does_not_leak_across_requests(app) -> None:
    """The cache is tied to the request, not the enclosing app context.

    A worker can hold one app context open across many requests. If the cache
    lived on ``g`` it would survive from one request into the next and serve a
    stale answer; tied to the request object it starts empty each time.
    """
    with app.app_context():
        with patch(
            "superset.subjects.utils._query_user_subject_ids", return_value=[7, 8]
        ) as query:
            with app.test_request_context("/"):
                assert get_user_subject_ids(1) == [7, 8]
                assert get_user_subject_ids(1) == [7, 8]
                assert query.call_count == 1

        # Same app context, a new request. The membership changed underneath;
        # the second request must re-query rather than reuse the first's cache.
        with patch(
            "superset.subjects.utils._query_user_subject_ids", return_value=[9]
        ) as query:
            with app.test_request_context("/"):
                assert get_user_subject_ids(1) == [9]
                assert query.call_count == 1


def test_get_user_subject_ids_not_cached_outside_a_request(app_context) -> None:
    """Background tasks and CLI commands keep the uncached behaviour."""
    with patch(
        "superset.subjects.utils._query_user_subject_ids", return_value=[7]
    ) as query:
        get_user_subject_ids(1)
        get_user_subject_ids(1)
        assert query.call_count == 2


def test_get_user_subject_ids_returns_a_copy(app) -> None:
    """Callers hand this list on, so mutating it must not poison the cache."""
    with patch("superset.subjects.utils._query_user_subject_ids", return_value=[7]):
        with app.test_request_context("/"):
            first = get_user_subject_ids(1)
            first.append(999)
            assert get_user_subject_ids(1) == [7]


def test_get_user_subject_ids_serves_a_stale_set_within_the_request(app) -> None:
    """A subject added mid-request is not seen until the next request.

    This is the staleness window the docstring relies on: a create path can add
    a subject after the cache is warm, and this call keeps returning the set it
    first saw. It is safe because a subject created mid-request is not yet listed
    in any resource's editors or viewers, so a check that omits it returns the
    same access decision.
    """
    with app.test_request_context("/"):
        with patch("superset.subjects.utils._query_user_subject_ids", return_value=[7]):
            assert get_user_subject_ids(1) == [7]
        # Membership changed underneath, same request: the cache still answers 7.
        with patch(
            "superset.subjects.utils._query_user_subject_ids", return_value=[7, 99]
        ):
            assert get_user_subject_ids(1) == [7]


@pytest.fixture
def guest_roles(session: Session) -> tuple[list[Role], list[int]]:
    """Two persisted roles and the ids of their subjects."""
    Subject.metadata.create_all(session.get_bind())
    roles = [Role(name="guest_a"), Role(name="guest_b")]
    session.add_all(roles)
    session.flush()
    subject_ids = []
    for role in roles:
        subject = session.query(Subject).filter_by(role_id=role.id).one_or_none()
        if subject is None:
            subject = Subject(label=role.name, type=SubjectType.ROLE, role_id=role.id)
            session.add(subject)
            session.flush()
        subject_ids.append(subject.id)
    return roles, subject_ids


@contextmanager
def _count_subject_queries(session: Session) -> Iterator[list[str]]:
    """Collect the SELECTs that read the ``subjects`` table."""
    statements: list[str] = []

    def record(
        conn: Any, cursor: Any, statement: str, params: Any, ctx: Any, many: bool
    ) -> None:
        if "FROM subjects" in statement:
            statements.append(statement)

    engine = session.get_bind()
    event.listen(engine, "before_cursor_execute", record)
    try:
        yield statements
    finally:
        event.remove(engine, "before_cursor_execute", record)


def _guest(roles: list[Role]) -> GuestUser:
    return GuestUser(
        token={
            "user": {"username": "guest"},
            "resources": [],
            "rls_rules": [],
            "iat": 0,
            "exp": 0,
        },
        roles=roles,
    )


@with_feature_flags(EMBEDDED_SUPERSET=True)
def test_guest_viewer_checks_query_subjects_once_per_request(
    app: Any, session: Session, guest_roles: tuple[list[Role], list[int]]
) -> None:
    """Checking many charts for a guest reads the role's subjects once."""
    from superset import security_manager

    roles, subject_ids = guest_roles
    charts = [
        SimpleNamespace(
            editors=[], viewers=[SimpleNamespace(id=subject_ids[index % 2])]
        )
        for index in range(20)
    ]
    with app.test_request_context("/"):
        g.user = _guest(roles[:1])
        with _count_subject_queries(session) as statements:
            allowed = [security_manager.is_viewer(chart) for chart in charts]

    assert allowed == [True, False] * 10
    assert len(statements) == 1


@with_feature_flags(EMBEDDED_SUPERSET=True)
def test_guests_with_different_roles_do_not_share_subjects(
    app: Any, guest_roles: tuple[list[Role], list[int]]
) -> None:
    """Swapping the principal mid-request must not reuse the other's subjects."""
    from superset import security_manager

    roles, (subject_a, subject_b) = guest_roles
    chart = SimpleNamespace(editors=[], viewers=[SimpleNamespace(id=subject_a)])
    with app.test_request_context("/"):
        g.user = guest_a = _guest(roles[:1])
        assert security_manager.is_viewer(chart)

        # Same username, different role.
        with override_user(_guest(roles[1:])):
            assert not security_manager.is_viewer(chart)
            assert security_manager._current_subject_ids() == {subject_b}
        with override_user(_guest([])):
            assert not security_manager.is_viewer(chart)
        with override_user(_guest(roles)):
            assert security_manager._current_subject_ids() == {subject_a, subject_b}
        with override_user(None):
            assert security_manager._current_subject_ids() == set()
        assert security_manager.is_viewer(chart)

        # The roles of the same guest object change.
        guest_a.roles = roles[1:]
        assert not security_manager.is_viewer(chart)


def test_guest_and_user_caches_are_separate(app: Any) -> None:
    """A user id equal to a guest's role id must not cross over."""
    with (
        patch("superset.subjects.utils._query_user_subject_ids", return_value=[7]),
        patch(
            "superset.subjects.utils.subjects_from_roles",
            return_value=[_make_subject(8, SubjectType.ROLE)],
        ),
        app.test_request_context("/"),
    ):
        assert get_user_subject_ids(1) == [7]
        assert get_guest_subject_ids([1]) == [8]
        assert get_user_subject_ids(1) == [7]


def test_get_guest_subject_ids_unsaved_role_is_not_reused_once_saved(
    app: Any, session: Session, guest_roles: tuple[list[Role], list[int]]
) -> None:
    """A result for a role without an id does not stick once it gets one."""
    roles, subject_ids = guest_roles
    role = Role(name="unsaved")
    with app.test_request_context("/"):
        assert get_guest_subject_ids([role]) == []
        role.id = roles[0].id
        assert get_guest_subject_ids([role]) == subject_ids[:1]


def test_get_guest_subject_ids_missing_role_still_raises(app: Any) -> None:
    """An unresolved guest role keeps failing instead of caching an answer."""
    with app.test_request_context("/"):
        for _ in range(2):
            with pytest.raises(AttributeError):
                get_guest_subject_ids([None])


def test_get_guest_subject_ids_cache_does_not_leak_across_requests(
    app: Any, session: Session, guest_roles: tuple[list[Role], list[int]]
) -> None:
    """A revoked subject is gone in the next request of the same app context."""
    roles, subject_ids = guest_roles
    with app.app_context():
        with app.test_request_context("/"):
            assert get_guest_subject_ids(roles[:1]) == subject_ids[:1]
            session.query(Subject).filter_by(id=subject_ids[0]).delete()
            # The staleness window ends with the request.
            assert get_guest_subject_ids(roles[:1]) == subject_ids[:1]
        with app.test_request_context("/"):
            assert get_guest_subject_ids(roles[:1]) == []


def test_get_guest_subject_ids_not_cached_outside_a_request(
    app_context: None, session: Session, guest_roles: tuple[list[Role], list[int]]
) -> None:
    """Background tasks and CLI commands keep the uncached behaviour."""
    roles, subject_ids = guest_roles
    assert not has_request_context()
    with _count_subject_queries(session) as statements:
        assert get_guest_subject_ids(roles[:1]) == subject_ids[:1]
        assert get_guest_subject_ids(roles[:1]) == subject_ids[:1]
    assert len(statements) == 2


def test_get_guest_subject_ids_returns_a_copy(
    app: Any, guest_roles: tuple[list[Role], list[int]]
) -> None:
    """Mutating a result must not add subjects to the cached one."""
    roles, subject_ids = guest_roles
    with app.test_request_context("/"):
        get_guest_subject_ids(roles[:1]).append(subject_ids[1])
        assert get_guest_subject_ids(roles[:1]) == subject_ids[:1]


# --------------------------------------------------------------------------
# ENABLE_VIEWERS gate on viewer writes
# --------------------------------------------------------------------------


@patch("superset.commands.utils.is_feature_enabled", return_value=False)
@patch("superset.commands.utils.populate_subject_list")
def test_populate_subjects_rejects_viewers_when_flag_disabled(mock_populate, mock_flag):
    """Viewers are enforced regardless of the flag, so a create payload must
    not be able to add them while the flag hides them from the UI."""
    editor_s = [_make_subject(1)]
    viewer_s = [_make_subject(2)]
    mock_populate.side_effect = [editor_s, viewer_s]

    props: dict = {"editors": [1], "viewers": [2]}
    populate_subjects(props, exceptions := [])

    assert props["editors"] == editor_s
    assert props["viewers"] == [2]  # left as raw IDs; command raises
    assert len(exceptions) == 1
    assert isinstance(exceptions[0], ViewersDisabledValidationError)
    mock_flag.assert_called_with("ENABLE_VIEWERS")


@patch("superset.commands.utils.is_feature_enabled", return_value=False)
@patch("superset.commands.utils.populate_subject_list")
def test_populate_subjects_accepts_empty_viewers_when_flag_disabled(
    mock_populate, mock_flag
):
    editor_s = [_make_subject(1)]
    mock_populate.side_effect = [editor_s, []]

    props: dict = {"editors": [1], "viewers": []}
    populate_subjects(props, exceptions := [])

    assert props["viewers"] == []
    assert not exceptions


@patch("superset.commands.utils.is_feature_enabled", return_value=True)
@patch("superset.commands.utils.populate_subject_list")
def test_populate_subjects_accepts_viewers_when_flag_enabled(mock_populate, mock_flag):
    viewer_s = [_make_subject(2)]
    mock_populate.side_effect = [[_make_subject(1)], viewer_s]

    props: dict = {"editors": [1], "viewers": [2]}
    populate_subjects(props, exceptions := [])

    assert props["viewers"] == viewer_s
    assert not exceptions


@patch("superset.commands.utils.is_feature_enabled", return_value=False)
@patch("superset.commands.utils.compute_subject_list")
def test_compute_subjects_rejects_new_viewers_when_flag_disabled(
    mock_compute, mock_flag
):
    model = MagicMock()
    model.editors = [_make_subject(1)]
    model.viewers = [_make_subject(2)]
    mock_compute.side_effect = [model.editors, [_make_subject(2), _make_subject(3)]]

    props: dict = {"viewers": [2, 3]}
    compute_subjects(model, props, exceptions := [])

    assert len(exceptions) == 1
    assert isinstance(exceptions[0], ViewersDisabledValidationError)


@patch("superset.commands.utils.is_feature_enabled", return_value=False)
@patch("superset.commands.utils.compute_subject_list")
def test_compute_subjects_allows_removing_viewers_when_flag_disabled(
    mock_compute, mock_flag
):
    """Clearing stale viewers (the only way to lift a hidden restriction)
    must keep working while the flag is off; so must re-sending the current
    list, which round-tripping API clients do."""
    model = MagicMock()
    model.editors = [_make_subject(1)]
    model.viewers = [_make_subject(2), _make_subject(3)]

    # Clear
    mock_compute.side_effect = [model.editors, []]
    props: dict = {"viewers": []}
    compute_subjects(model, props, exceptions := [])
    assert props["viewers"] == []
    assert not exceptions

    # Shrink
    mock_compute.reset_mock(side_effect=True)
    mock_compute.side_effect = [model.editors, [_make_subject(2)]]
    props = {"viewers": [2]}
    compute_subjects(model, props, exceptions := [])
    assert [s.id for s in props["viewers"]] == [2]
    assert not exceptions

    # Unchanged round-trip
    mock_compute.reset_mock(side_effect=True)
    mock_compute.side_effect = [model.editors, list(model.viewers)]
    props = {"viewers": [2, 3]}
    compute_subjects(model, props, exceptions := [])
    assert not exceptions


@patch("superset.commands.utils.is_feature_enabled", return_value=False)
@patch("superset.commands.utils.compute_subject_list")
def test_compute_subjects_preserves_viewers_when_payload_omits_them(
    mock_compute, mock_flag
):
    """An update that does not mention viewers keeps the existing list even
    while the flag is off; only explicit additions are blocked."""
    model = MagicMock()
    model.editors = [_make_subject(1)]
    model.viewers = [_make_subject(2)]
    mock_compute.side_effect = [model.editors, list(model.viewers)]

    props: dict = {"editors": [1]}
    compute_subjects(model, props, exceptions := [])

    assert [s.id for s in props["viewers"]] == [2]
    assert not exceptions
    mock_flag.assert_not_called()
