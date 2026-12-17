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

"""
Unit tests for BaseDAO functionality. Most use mocks and no database; the
``upsert`` tests at the end run against an in-memory SQLite session.
"""

from unittest.mock import MagicMock, Mock, patch

import pytest
from sqlalchemy import Boolean, Column, Integer, String, UniqueConstraint
from sqlalchemy.exc import OperationalError, SQLAlchemyError, StatementError
from sqlalchemy.orm import declarative_base, Session
from sqlalchemy.orm.exc import MultipleResultsFound
from superset_core.common.models import CoreModel

from superset.daos.base import BaseDAO, ColumnOperatorEnum
from superset.daos.exceptions import DAOFindFailedError


class MockModel(CoreModel):
    __abstract__ = True  # Prevent SQLAlchemy from trying to create a table

    def __init__(self, id=1, name="test"):
        self.id = id
        self.name = name


class TestDAO(BaseDAO[MockModel]):
    model_cls = MockModel


class TestDAOWithNoneModel(BaseDAO[MockModel]):
    model_cls = None


# =============================================================================
# Unit Tests - These tests use mocks and don't touch the database
# =============================================================================


def test_column_operator_enum_apply_method() -> None:  # noqa: C901
    """
    Test that the apply method works correctly for each operator.
    This verifies the actual SQL generation for each operator.
    """
    Base_test = declarative_base()  # noqa: N806

    class TestModel(Base_test):  # type: ignore
        __tablename__ = "test_model"
        id = Column(Integer, primary_key=True)
        name = Column(String(50))
        age = Column(Integer)
        active = Column(Boolean)

    # Test each operator's apply method
    test_cases = [
        # (operator, column, value, expected_sql_fragment)
        (ColumnOperatorEnum.eq, TestModel.name, "test", "test_model.name = 'test'"),
        (ColumnOperatorEnum.ne, TestModel.name, "test", "test_model.name != 'test'"),
        (ColumnOperatorEnum.sw, TestModel.name, "test", "test_model.name LIKE 'test%'"),
        (ColumnOperatorEnum.ew, TestModel.name, "test", "test_model.name LIKE '%test'"),
        (
            ColumnOperatorEnum.ct,
            TestModel.name,
            "test",
            "lower(test_model.name) LIKE lower('%test%')",
        ),
        (ColumnOperatorEnum.in_, TestModel.id, [1, 2, 3], "test_model.id IN (1, 2, 3)"),
        (
            ColumnOperatorEnum.nin,
            TestModel.id,
            [1, 2, 3],
            "test_model.id NOT IN (1, 2, 3)",
        ),
        (ColumnOperatorEnum.gt, TestModel.age, 25, "test_model.age > 25"),
        (ColumnOperatorEnum.gte, TestModel.age, 25, "test_model.age >= 25"),
        (ColumnOperatorEnum.lt, TestModel.age, 25, "test_model.age < 25"),
        (ColumnOperatorEnum.lte, TestModel.age, 25, "test_model.age <= 25"),
        (
            ColumnOperatorEnum.like,
            TestModel.name,
            "test",
            "test_model.name LIKE '%test%'",
        ),
        (
            ColumnOperatorEnum.ilike,
            TestModel.name,
            "test",
            "lower(test_model.name) LIKE lower('%test%')",
        ),
        (ColumnOperatorEnum.is_null, TestModel.name, None, "test_model.name IS NULL"),
        (
            ColumnOperatorEnum.is_not_null,
            TestModel.name,
            None,
            "test_model.name IS NOT NULL",
        ),
    ]

    for operator, column, value, expected_sql_fragment in test_cases:
        # Apply the operator
        result = operator.apply(column, value)

        # Convert to string to check SQL generation
        sql_str = str(result.compile(compile_kwargs={"literal_binds": True}))

        # Normalize whitespace for comparison
        normalized_sql = " ".join(sql_str.split())
        normalized_expected = " ".join(expected_sql_fragment.split())

        # Assert the exact SQL fragment is present
        assert normalized_expected in normalized_sql, (
            f"Expected SQL fragment '{expected_sql_fragment}' not found in generated "
            f"SQL: '{sql_str}' "
            f"for operator {operator.name}"
        )

    # Test that all operators are covered
    all_operators = set(ColumnOperatorEnum)
    tested_operators = {
        ColumnOperatorEnum.eq,
        ColumnOperatorEnum.ne,
        ColumnOperatorEnum.sw,
        ColumnOperatorEnum.ew,
        ColumnOperatorEnum.ct,
        ColumnOperatorEnum.in_,
        ColumnOperatorEnum.nin,
        ColumnOperatorEnum.gt,
        ColumnOperatorEnum.gte,
        ColumnOperatorEnum.lt,
        ColumnOperatorEnum.lte,
        ColumnOperatorEnum.like,
        ColumnOperatorEnum.ilike,
        ColumnOperatorEnum.is_null,
        ColumnOperatorEnum.is_not_null,
    }

    # Ensure we've tested all operators
    assert tested_operators == all_operators, (
        f"Missing operators: {all_operators - tested_operators}"
    )


def test_find_by_ids_sqlalchemy_error_with_model_cls():
    """Test SQLAlchemyError in find_by_ids shows proper model name
    when model_cls is set"""

    with (
        patch("superset.daos.base.db") as mock_db,
        patch("superset.daos.base.getattr") as mock_getattr,
    ):
        mock_session = Mock()
        mock_db.session = mock_session

        # Mock the id column to have an in_ method
        mock_id_col = Mock()
        mock_id_col.in_.return_value = Mock()
        mock_getattr.return_value = mock_id_col

        mock_query = Mock()
        mock_session.query.return_value = mock_query
        mock_query.filter.return_value = mock_query
        mock_query.all.side_effect = SQLAlchemyError("Database error")

        with pytest.raises(DAOFindFailedError) as exc_info:
            TestDAO.find_by_ids([1, 2])

        assert "Failed to find MockModel with ids: [1, 2]" in str(exc_info.value)


def test_find_by_ids_sqlalchemy_error_with_none_model_cls():
    """Test SQLAlchemyError in find_by_ids shows 'Unknown' when model_cls is None"""

    with (
        patch("superset.daos.base.db") as mock_db,
        patch("superset.daos.base.getattr") as mock_getattr,
    ):
        mock_session = Mock()
        mock_db.session = mock_session

        # Mock the id column to have an in_ method but return from a None model_cls
        mock_id_col = Mock()
        mock_id_col.in_.return_value = Mock()
        mock_getattr.return_value = mock_id_col

        mock_query = Mock()
        mock_session.query.return_value = mock_query
        mock_query.filter.return_value = mock_query
        mock_query.all.side_effect = SQLAlchemyError("Database error")

        # Set model_cls to None but allow method to proceed past guard clause
        with patch.object(TestDAOWithNoneModel, "model_cls", None):
            with pytest.raises(DAOFindFailedError) as exc_info:
                TestDAOWithNoneModel.find_by_ids([1, 2])

        assert "Failed to find Unknown with ids: [1, 2]" in str(exc_info.value)


def test_find_by_ids_successful_execution():
    """Test that find_by_ids works normally when no SQLAlchemyError occurs"""

    with (
        patch("superset.daos.base.db") as mock_db,
        patch("superset.daos.base.getattr") as mock_getattr,
    ):
        mock_session = Mock()
        mock_db.session = mock_session

        # Mock the id column to have an in_ method
        mock_id_col = Mock()
        mock_id_col.in_.return_value = Mock()
        mock_getattr.return_value = mock_id_col

        mock_query = Mock()
        mock_session.query.return_value = mock_query
        mock_query.filter.return_value = mock_query

        expected_results = [MockModel(1, "test1"), MockModel(2, "test2")]
        mock_query.all.return_value = expected_results

        results = TestDAO.find_by_ids([1, 2])

        assert results == expected_results
        mock_query.all.assert_called_once()


def test_find_by_ids_empty_list():
    """Test that find_by_ids returns empty list when model_ids is empty"""

    with patch("superset.daos.base.getattr") as mock_getattr:
        mock_getattr.return_value = None

        results = TestDAO.find_by_ids([])

        assert results == []


def test_find_by_ids_none_id_column():
    """Test that find_by_ids returns empty list when id column doesn't exist"""

    with patch("superset.daos.base.getattr") as mock_getattr:
        mock_getattr.return_value = None

        results = TestDAO.find_by_ids([1, 2, 3])

        assert results == []


def _make_operational_error() -> OperationalError:
    """Build an OperationalError resembling a transient connection drop."""
    return OperationalError(
        "SELECT 1",
        {},
        Exception("SSL connection has been closed unexpectedly"),
    )


def test_find_by_ids_operational_error_propagates():
    """A transient OperationalError from query.all() must propagate as itself,
    not be masked as a 400 DAOFindFailedError ("record doesn't exist")."""

    with (
        patch("superset.daos.base.db") as mock_db,
        patch("superset.daos.base.getattr") as mock_getattr,
    ):
        mock_session = Mock()
        mock_db.session = mock_session

        mock_id_col = Mock()
        mock_id_col.in_.return_value = Mock()
        mock_getattr.return_value = mock_id_col

        mock_query = Mock()
        mock_session.query.return_value = mock_query
        mock_query.filter.return_value = mock_query
        mock_query.all.side_effect = _make_operational_error()

        with pytest.raises(OperationalError):
            TestDAO.find_by_ids([1, 2])


def test_convert_value_for_column_rejects_non_numeric_string_for_int_column():
    """A non-numeric string id (e.g. the JS literal "undefined" sent by a
    buggy client) must be rejected instead of being passed through to the
    database, where it would raise a DataError."""

    int_column = Column("id", Integer)

    assert TestDAO._convert_value_for_column(int_column, "undefined") is None
    assert TestDAO._convert_value_for_column(int_column, "not-a-number") is None
    assert TestDAO._convert_value_for_column(int_column, "1_0") is None
    assert TestDAO._convert_value_for_column(int_column, "10") == 10


def test_convert_value_for_column_accepts_numeric_string_for_int_column():
    """A numeric string id should still be converted to an int so it can be
    used in an equality/IN filter against an integer column."""

    int_column = Column("id", Integer)

    assert TestDAO._convert_value_for_column(int_column, "42") == 42


def test_convert_value_for_column_passes_through_int_for_int_column():
    int_column = Column("id", Integer)

    assert TestDAO._convert_value_for_column(int_column, 42) == 42


def test_find_by_ids_filters_out_non_numeric_string_ids():
    """find_by_ids should drop ids like "undefined" before querying rather
    than letting them reach the database, returning an empty list (which
    callers map to a clean 404/NotFound instead of a 500)."""

    with patch("superset.daos.base.getattr") as mock_getattr:
        mock_getattr.return_value = Column("id", Integer)

        results = TestDAO.find_by_ids(["undefined"])

        assert results == []


def test_find_by_id_or_uuid_operational_error_propagates():
    """find_by_id_or_uuid catches StatementError to absorb coercion errors;
    an OperationalError (a StatementError subclass) must still propagate."""

    with (
        patch("superset.daos.base.db") as mock_db,
        patch("superset.daos.base.getattr") as mock_getattr,
    ):
        mock_session = Mock()
        mock_db.session = mock_session
        mock_getattr.return_value = Mock()

        mock_query = Mock()
        mock_session.query.return_value = mock_query
        mock_query.filter.return_value = mock_query
        mock_query.one_or_none.side_effect = _make_operational_error()

        with pytest.raises(OperationalError):
            TestDAO.find_by_id_or_uuid("1")


def test_find_by_id_or_uuid_statement_error_still_returns_none():
    """A genuine coercion StatementError is still absorbed as None (unchanged)."""

    with (
        patch("superset.daos.base.db") as mock_db,
        patch("superset.daos.base.getattr") as mock_getattr,
    ):
        mock_session = Mock()
        mock_db.session = mock_session
        mock_getattr.return_value = Mock()

        mock_query = Mock()
        mock_session.query.return_value = mock_query
        mock_query.filter.return_value = mock_query
        mock_query.one_or_none.side_effect = StatementError(
            "invalid input", "SELECT 1", {}, Exception("coercion")
        )

        assert TestDAO.find_by_id_or_uuid("not-a-uuid") is None


def test_find_by_id_or_uuid_non_decimal_digit_treated_as_uuid():
    """A string like "²" (superscript 2) is Unicode "digit" but not
    "decimal": str.isdigit() is True for it, yet int() rejects it. Must be
    routed to the uuid branch instead of crashing on int(model_id_or_uuid)."""

    with (
        patch("superset.daos.base.db") as mock_db,
        patch("superset.daos.base.getattr") as mock_getattr,
    ):
        mock_session = Mock()
        mock_db.session = mock_session
        id_column, uuid_column = MagicMock(), MagicMock()
        id_filter, uuid_filter = Mock(name="id_filter"), Mock(name="uuid_filter")
        id_column.__eq__.return_value = id_filter
        uuid_column.__eq__.return_value = uuid_filter
        mock_getattr.side_effect = [id_column, uuid_column]

        mock_query = Mock()
        mock_session.query.return_value = mock_query
        mock_query.filter.return_value = mock_query
        mock_query.one_or_none.return_value = None

        TestDAO.find_by_id_or_uuid("²")

        mock_query.filter.assert_called_once_with(uuid_filter)


def test_find_by_column_operational_error_propagates():
    """_find_by_column catches StatementError to absorb coercion errors;
    an OperationalError (a StatementError subclass) must still propagate."""

    with (
        patch("superset.daos.base.db") as mock_db,
        patch("superset.daos.base.getattr") as mock_getattr,
        patch("superset.daos.base.hasattr", return_value=True),
        patch.object(TestDAO, "_apply_base_filter", side_effect=lambda q, *a, **k: q),
        patch.object(TestDAO, "_convert_value_for_column", return_value="value"),
    ):
        mock_session = Mock()
        mock_db.session = mock_session
        mock_getattr.return_value = Mock()

        mock_query = Mock()
        mock_session.query.return_value = mock_query
        mock_query.filter.return_value = mock_query
        mock_query.one_or_none.side_effect = _make_operational_error()

        with pytest.raises(OperationalError):
            TestDAO._find_by_column("name", "test")


def test_find_by_column_statement_error_still_returns_none():
    """A genuine coercion StatementError is still absorbed as None (unchanged)."""

    with (
        patch("superset.daos.base.db") as mock_db,
        patch("superset.daos.base.getattr") as mock_getattr,
        patch("superset.daos.base.hasattr", return_value=True),
        patch.object(TestDAO, "_apply_base_filter", side_effect=lambda q, *a, **k: q),
        patch.object(TestDAO, "_convert_value_for_column", return_value="value"),
    ):
        mock_session = Mock()
        mock_db.session = mock_session
        mock_getattr.return_value = Mock()

        mock_query = Mock()
        mock_session.query.return_value = mock_query
        mock_query.filter.return_value = mock_query
        mock_query.one_or_none.side_effect = StatementError(
            "invalid input", "SELECT 1", {}, Exception("coercion")
        )

        assert TestDAO._find_by_column("name", "test") is None


def _list_with_page_size(page_size: int) -> Mock:
    """
    Run ``BaseDAO.list`` with a mocked query chain and return the mock query so
    the ``.limit()`` call (the effective page size) can be inspected.
    """
    mock_query = Mock()
    # Every chainable call returns the same mock so the chain is easy to inspect
    mock_query.options.return_value = mock_query
    mock_query.filter.return_value = mock_query
    mock_query.order_by.return_value = mock_query
    mock_query.offset.return_value = mock_query
    mock_query.limit.return_value = mock_query
    mock_query.count.return_value = 0
    mock_query.all.return_value = []

    mock_data_model = Mock()
    mock_data_model.session.query.return_value = mock_query

    with (
        patch("superset.daos.base.SQLAInterface", return_value=mock_data_model),
        patch.object(TestDAO, "_apply_base_filter", side_effect=lambda q, **_: q),
    ):
        TestDAO.list(page=0, page_size=page_size)

    return mock_query


def test_list_page_size_oversized_is_clamped():
    """An oversized page_size is clamped to the configured maximum."""
    from flask import current_app

    max_page_size = current_app.config.get("SQLALCHEMY_DAO_MAX_PAGE_SIZE", 1000)
    mock_query = _list_with_page_size(max_page_size + 5000)

    mock_query.limit.assert_called_once_with(max_page_size)


def test_list_page_size_normal_unaffected():
    """A page_size within the allowed range is passed through unchanged."""
    mock_query = _list_with_page_size(50)

    mock_query.limit.assert_called_once_with(50)


def test_list_page_size_below_one_is_floored():
    """A non-positive page_size is floored to 1 (existing semantics)."""
    mock_query = _list_with_page_size(0)

    mock_query.limit.assert_called_once_with(1)


def test_like_operators_none_value_matches_no_rows() -> None:
    """A ``None`` value on a LIKE-family operator must match no rows.

    Mirrors SQL three-valued logic (``x LIKE NULL`` is NULL). The failure
    modes this pins against: raising ``AttributeError`` (``None`` has no
    ``.replace``) and, worse, coercing ``None`` to ``""`` — which builds a
    wildcard-only pattern (``%%``/``%``) that silently matches every row.
    """
    Base_test = declarative_base()  # noqa: N806

    class NoneValueModel(Base_test):  # type: ignore
        __tablename__ = "none_value_model"
        id = Column(Integer, primary_key=True)
        name = Column(String(50))

    like_family = [
        ColumnOperatorEnum.sw,
        ColumnOperatorEnum.ew,
        ColumnOperatorEnum.ct,
        ColumnOperatorEnum.like,
        ColumnOperatorEnum.ilike,
    ]
    for operator in like_family:
        clause = operator.apply(NoneValueModel.name, None)
        sql = str(clause.compile(compile_kwargs={"literal_binds": True}))
        assert sql.strip().lower() == "false", (
            f"{operator.name} with None should compile to a no-match clause, "
            f"got: {sql!r}"
        )
        assert "%" not in sql, (
            f"{operator.name} with None must not build a wildcard pattern "
            f"(would match every row): {sql!r}"
        )


def test_like_operators_non_string_value_matches_literally() -> None:
    """Non-string scalars (e.g. numeric JSON payloads) degrade to a literal
    match instead of raising ``AttributeError``."""
    Base_test = declarative_base()  # noqa: N806

    class NumericValueModel(Base_test):  # type: ignore
        __tablename__ = "numeric_value_model"
        id = Column(Integer, primary_key=True)
        name = Column(String(50))

    clause = ColumnOperatorEnum.ct.apply(NumericValueModel.name, 123)
    sql = str(clause.compile(compile_kwargs={"literal_binds": True}))
    assert "'%123%'" in sql


def test_like_operators_escape_wildcards_in_value() -> None:
    """User-supplied ``%``/``_`` are escaped, not treated as wildcards."""
    Base_test = declarative_base()  # noqa: N806

    class WildcardValueModel(Base_test):  # type: ignore
        __tablename__ = "wildcard_value_model"
        id = Column(Integer, primary_key=True)
        name = Column(String(50))

    clause = ColumnOperatorEnum.ct.apply(WildcardValueModel.name, "100%_done")
    sql = str(clause.compile(compile_kwargs={"literal_binds": True}))
    assert "100\\%\\_done" in sql


# =============================================================================
# upsert - these tests run against an in-memory SQLite session
# =============================================================================

UpsertBase = declarative_base()


class UpsertModel(UpsertBase):  # type: ignore
    """A table with an id and a (namespace, name) natural key."""

    __tablename__ = "upsert_model"
    __table_args__ = (UniqueConstraint("namespace", "name"),)
    id = Column(Integer, primary_key=True)
    namespace = Column(String(50), nullable=False)
    name = Column(String(50), nullable=False)
    value = Column(String(50))


class UpsertModelDAO(BaseDAO[UpsertModel]):
    """A DAO with the default ``upsert``."""


NATURAL_KEY = ["namespace", "name"]


@pytest.fixture
def upsert_session(session: Session) -> Session:
    """The in-memory session, with the ``upsert_model`` table created."""
    UpsertBase.metadata.create_all(session.get_bind())
    return session


def _stored(session: Session, value: str = "old") -> UpsertModel:
    """Flush a row for the ``app``/``key`` natural key."""
    row = UpsertModel(namespace="app", name="key", value=value)
    session.add(row)
    session.flush()
    return row


def test_upsert_creates_a_missing_row(upsert_session: Session) -> None:
    row = UpsertModelDAO.upsert(
        attributes={"namespace": "app", "name": "key", "value": "new"},
        lookup_columns=NATURAL_KEY,
    )

    assert row in upsert_session.new
    upsert_session.flush()
    assert upsert_session.query(UpsertModel).one().value == "new"


def test_upsert_updates_the_row_matching_lookup_columns(
    upsert_session: Session,
) -> None:
    stored = _stored(upsert_session)

    row = UpsertModelDAO.upsert(
        attributes={"namespace": "app", "name": "key", "value": "new"},
        lookup_columns=NATURAL_KEY,
    )

    assert row is stored
    assert row.value == "new"
    assert upsert_session.query(UpsertModel).count() == 1


def test_upsert_updates_the_row_matching_the_id(upsert_session: Session) -> None:
    stored = _stored(upsert_session)

    row = UpsertModelDAO.upsert(attributes={"id": stored.id, "value": "new"})

    assert row is stored
    assert row.value == "new"


def test_upsert_creates_without_a_lookup_when_there_is_no_id(
    upsert_session: Session,
) -> None:
    with patch.object(UpsertModelDAO, "find_one_or_none") as find:
        row = UpsertModelDAO.upsert(attributes={"namespace": "app", "name": "key"})

    find.assert_not_called()
    assert row in upsert_session.new


def test_upsert_twice_before_a_flush_gives_one_row(upsert_session: Session) -> None:
    """The lookup autoflushes the pending row, so the second call updates it."""
    attributes = {"namespace": "app", "name": "key"}
    first = UpsertModelDAO.upsert(
        attributes={**attributes, "value": "one"}, lookup_columns=NATURAL_KEY
    )
    second = UpsertModelDAO.upsert(
        attributes={**attributes, "value": "two"}, lookup_columns=NATURAL_KEY
    )

    assert second is first
    assert upsert_session.query(UpsertModel).one().value == "two"


def test_upsert_updates_an_item_in_the_session(upsert_session: Session) -> None:
    stored = _stored(upsert_session)

    with patch.object(UpsertModelDAO, "find_one_or_none") as find:
        row = UpsertModelDAO.upsert(stored, {"value": "new"})

    find.assert_not_called()
    assert row is stored
    assert row.value == "new"


def test_upsert_merges_a_new_item_carrying_a_stored_id(
    upsert_session: Session,
) -> None:
    stored = _stored(upsert_session)

    row = UpsertModelDAO.upsert(
        UpsertModel(id=stored.id, namespace="app", name="key", value="new")
    )

    assert row is stored
    assert row.value == "new"
    assert upsert_session.query(UpsertModel).count() == 1


def test_upsert_reads_lookup_values_from_the_item(upsert_session: Session) -> None:
    row = UpsertModelDAO.upsert(
        UpsertModel(namespace="app", name="key"),
        {"value": "new"},
        lookup_columns=NATURAL_KEY,
    )

    assert row in upsert_session.new
    assert row.value == "new"


def test_upsert_rejects_a_new_item_matching_lookup_columns(
    upsert_session: Session,
) -> None:
    _stored(upsert_session)

    with pytest.raises(ValueError, match="already exists"):
        UpsertModelDAO.upsert(
            UpsertModel(namespace="app", name="key", value="new"),
            lookup_columns=NATURAL_KEY,
        )


def test_upsert_merges_back_a_detached_item_whose_row_is_gone(
    upsert_session: Session,
) -> None:
    """``create`` would re-attach the item as stored and never insert it."""
    stored = _stored(upsert_session)
    upsert_session.expunge(stored)
    upsert_session.query(UpsertModel).delete()

    row = UpsertModelDAO.upsert(stored, {"value": "new"})

    assert row in upsert_session.new
    upsert_session.flush()
    assert upsert_session.query(UpsertModel).one().value == "new"


@pytest.mark.parametrize("lookup_columns", ["name", []])
def test_upsert_rejects_empty_or_string_lookup_columns(
    upsert_session: Session, lookup_columns: list[str] | str
) -> None:
    with pytest.raises(ValueError, match="non-empty list"):
        UpsertModelDAO.upsert(
            attributes={"namespace": "app", "name": "key"},
            lookup_columns=lookup_columns,
        )

    assert not upsert_session.new


def test_upsert_raises_when_several_rows_match(upsert_session: Session) -> None:
    _stored(upsert_session)
    upsert_session.add(UpsertModel(namespace="app", name="other", value="old"))
    upsert_session.flush()

    with pytest.raises(MultipleResultsFound):
        UpsertModelDAO.upsert(attributes={"value": "old"}, lookup_columns=["value"])


def test_upsert_requires_every_lookup_value(upsert_session: Session) -> None:
    with pytest.raises(ValueError, match="name"):
        UpsertModelDAO.upsert(
            attributes={"namespace": "app"}, lookup_columns=NATURAL_KEY
        )

    assert not upsert_session.new


def test_upsert_skips_the_base_filter(upsert_session: Session) -> None:
    stored = _stored(upsert_session)

    with patch.object(UpsertModelDAO, "base_filter") as base_filter:
        row = UpsertModelDAO.upsert(attributes={"id": stored.id, "value": "new"})

    base_filter.assert_not_called()
    assert row is stored


def test_upsert_does_not_commit(upsert_session: Session) -> None:
    _stored(upsert_session)

    with patch.object(upsert_session, "commit") as commit:
        UpsertModelDAO.upsert(
            attributes={"namespace": "app", "name": "key", "value": "new"},
            lookup_columns=NATURAL_KEY,
        )
        UpsertModelDAO.upsert(
            attributes={"namespace": "app", "name": "other"},
            lookup_columns=NATURAL_KEY,
        )

    commit.assert_not_called()
