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
import pytest
from sqlalchemy.orm import Session

from superset.connectors.sqla.models import SqlaTable
from superset.daos.base import ColumnOperator
from superset.daos.dataset import DatasetDAO
from superset.models.core import Database


@pytest.mark.parametrize(
    "dt_format,valid",
    [
        ("epoch_s", True),
        ("epoch_ms", True),
        ("epoch_us", True),
        ("%Y-%m-%dT%H:%M:%S.%f", True),
        ("%d%m%Y", False),
        ("epoch_ns", False),
    ],
)
def test_validate_python_date_format(dt_format: str, valid: bool) -> None:
    assert DatasetDAO.validate_python_date_format(dt_format) is valid


@pytest.fixture
def certification_datasets(session: Session) -> None:
    """Rows spanning certified and uncertified datasets."""
    SqlaTable.metadata.create_all(session.get_bind())  # pylint: disable=no-member
    database = Database(database_name="cert_db", sqlalchemy_uri="sqlite://")
    rows = [
        SqlaTable(table_name="uncert", database=database, extra=None),
        SqlaTable(
            table_name="cert_team",
            database=database,
            extra=(
                '{"certification": {"certified_by": "Data Analytics Team",'
                ' "details": "Source of Truth for quotes."}}'
            ),
        ),
        SqlaTable(
            table_name="cert_compact",
            database=database,
            extra='{"certification":{"certified_by":"Data Analytics Team"}}',
        ),
        SqlaTable(
            table_name="cert_no_name",
            database=database,
            extra='{"certification": {"details": "why certified"}}',
        ),
        SqlaTable(
            table_name="stray_name",
            database=database,
            extra='{"note": {"certified_by": "Data Analytics Team"}}',
        ),
    ]
    session.add_all(rows)
    session.commit()


def filter_names(session: Session, *operators: ColumnOperator) -> set[str]:
    query = DatasetDAO.apply_column_operators(session.query(SqlaTable), list(operators))
    return {row.table_name for row in query.all()}


class TestDatasetCertificationFilters:
    def test_certified_eq_true(
        self, session: Session, certification_datasets: None
    ) -> None:
        assert filter_names(
            session, ColumnOperator(col="certified", opr="eq", value=True)
        ) == {"cert_team", "cert_compact", "cert_no_name"}

    def test_certified_eq_false(
        self, session: Session, certification_datasets: None
    ) -> None:
        assert filter_names(
            session, ColumnOperator(col="certified", opr="eq", value=False)
        ) == {"uncert", "stray_name"}

    def test_certified_requires_boolean(
        self, session: Session, certification_datasets: None
    ) -> None:
        with pytest.raises(ValueError, match="boolean"):
            filter_names(
                session, ColumnOperator(col="certified", opr="eq", value="true")
            )

    def test_certified_rejects_other_operators(
        self, session: Session, certification_datasets: None
    ) -> None:
        with pytest.raises(ValueError, match="certified only supports"):
            filter_names(
                session, ColumnOperator(col="certified", opr="like", value=True)
            )

    def test_certified_combines_with_other_filters(
        self, session: Session, certification_datasets: None
    ) -> None:
        assert filter_names(
            session,
            ColumnOperator(col="certified", opr="eq", value=True),
            ColumnOperator(col="table_name", opr="sw", value="cert_"),
        ) == {"cert_team", "cert_compact", "cert_no_name"}
        assert filter_names(
            session,
            ColumnOperator(col="certified", opr="eq", value=False),
            ColumnOperator(col="table_name", opr="eq", value="stray_name"),
        ) == {"stray_name"}
