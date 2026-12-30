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

import pytest
from pytest_mock import MockerFixture
from sqlalchemy.orm.session import Session

from superset.utils.core import DatasourceType


@pytest.fixture
def session_with_data(session: Session) -> Iterator[Session]:
    from superset.models.core import FavStar  # noqa: F401
    from superset.models.slice import Slice

    engine = session.get_bind()
    Slice.metadata.create_all(engine)  # pylint: disable=no-member

    slice_obj = Slice(
        id=1,
        datasource_id=1,
        datasource_type=DatasourceType.TABLE,
        datasource_name="tmp_perm_table",
        slice_name="slice_name",
    )
    session.add(slice_obj)

    session.commit()
    yield session
    session.rollback()


@pytest.fixture
def current_user_id(mocker: MockerFixture) -> int:
    """Patch the current user, since favorites belong to a user."""
    mocker.patch("superset.daos.chart.get_user_id", return_value=1)
    return 1


def test_slice_find_by_id_skip_base_filter(session_with_data: Session) -> None:
    from superset.daos.chart import ChartDAO
    from superset.models.slice import Slice

    result = ChartDAO.find_by_id(1, skip_base_filter=True)

    assert result
    assert 1 == result.id
    assert "slice_name" == result.slice_name
    assert isinstance(result, Slice)


def test_datasource_find_by_id_skip_base_filter_not_found(
    session_with_data: Session,
) -> None:
    from superset.daos.chart import ChartDAO

    result = ChartDAO.find_by_id(125326326, skip_base_filter=True)
    assert result is None


def test_add_favorite(session_with_data: Session, current_user_id: int) -> None:
    from superset.daos.chart import ChartDAO

    chart = ChartDAO.find_by_id(1, skip_base_filter=True)
    assert chart is not None
    assert len(ChartDAO.favorited_ids([chart])) == 0

    ChartDAO.add_favorite(chart)
    assert len(ChartDAO.favorited_ids([chart])) == 1

    ChartDAO.add_favorite(chart)
    assert len(ChartDAO.favorited_ids([chart])) == 1


def test_remove_favorite(session_with_data: Session, current_user_id: int) -> None:
    from superset.daos.chart import ChartDAO

    chart = ChartDAO.find_by_id(1, skip_base_filter=True)
    assert chart is not None
    assert len(ChartDAO.favorited_ids([chart])) == 0

    ChartDAO.add_favorite(chart)
    assert len(ChartDAO.favorited_ids([chart])) == 1

    ChartDAO.remove_favorite(chart)
    assert len(ChartDAO.favorited_ids([chart])) == 0

    ChartDAO.remove_favorite(chart)
    assert len(ChartDAO.favorited_ids([chart])) == 0


def _favstar_rows(session: Session) -> int:
    from superset.models.core import FavStar, FavStarClassName

    return (
        session.query(FavStar)
        .filter(FavStar.class_name == FavStarClassName.CHART)
        .count()
    )


def test_add_favorite_twice_keeps_one_row(
    session_with_data: Session, current_user_id: int
) -> None:
    """
    Favoriting twice stores one row, does not raise, and leaves the session
    usable with earlier pending changes intact.
    """
    from superset.daos.chart import ChartDAO

    chart = ChartDAO.find_by_id(1, skip_base_filter=True)
    assert chart is not None
    chart.slice_name = "renamed"

    ChartDAO.add_favorite(chart)
    ChartDAO.add_favorite(chart)
    session_with_data.commit()

    assert _favstar_rows(session_with_data) == 1
    reloaded = ChartDAO.find_by_id(1, skip_base_filter=True)
    assert reloaded is not None
    assert reloaded.slice_name == "renamed"


def test_add_favorite_without_user_is_a_noop(session_with_data: Session) -> None:
    """
    With no user id nothing is stored: NULL user ids never collide in the
    unique constraint, so they would pile up.
    """
    from superset.daos.chart import ChartDAO

    chart = ChartDAO.find_by_id(1, skip_base_filter=True)
    assert chart is not None

    ChartDAO.add_favorite(chart)
    ChartDAO.add_favorite(chart)

    assert _favstar_rows(session_with_data) == 0


def test_remove_favorite_removes_duplicate_rows(
    session_with_data: Session, current_user_id: int
) -> None:
    """
    remove_favorite deletes every matching row, so duplicates left on a
    database without the unique constraint do not make it raise.
    """
    from sqlalchemy import Column, MetaData, Table

    from superset.daos.chart import ChartDAO
    from superset.models.core import FavStar, FavStarClassName

    # Rebuild favstar without the unique constraint, as on a database that has
    # not run the migration adding it.
    engine = session_with_data.get_bind()
    FavStar.__table__.drop(engine)  # pylint: disable=no-member
    unconstrained = MetaData()
    Table(
        "favstar",
        unconstrained,
        *(
            Column(c.name, c.type, primary_key=c.primary_key)
            for c in FavStar.__table__.columns  # pylint: disable=no-member
        ),
    )
    unconstrained.create_all(engine)

    chart = ChartDAO.find_by_id(1, skip_base_filter=True)
    assert chart is not None
    for _ in range(2):
        session_with_data.add(
            FavStar(
                class_name=FavStarClassName.CHART,
                obj_id=chart.id,
                user_id=current_user_id,
            )
        )
    session_with_data.commit()
    assert _favstar_rows(session_with_data) == 2

    ChartDAO.remove_favorite(chart)

    assert _favstar_rows(session_with_data) == 0
