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
"""Chart data requests whose SQL fragments contain sub-queries read only tables
the user may access."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any, Callable

import pytest
from sqlalchemy import text

from superset import security_manager
from superset.common.chart_data import ChartDataResultType
from superset.connectors.sqla.models import SqlaTable
from superset.extensions import db
from superset.utils.database import get_example_database
from tests.integration_tests.conftest import with_feature_flags
from tests.integration_tests.test_app import app  # noqa: F401

CHART_DATA_URI = "api/v1/chart/data"
USERNAME = "subquery_reader"
UNGRANTED_VALUE = "subquery-ungranted-value"


@pytest.fixture
def secret_table() -> Iterator[str]:
    """A table in the dataset's database that no dataset exposes."""
    with get_example_database().get_sqla_engine() as engine:
        with engine.begin() as conn:
            conn.execute(text("CREATE TABLE subquery_secret (secret VARCHAR(255))"))
            conn.execute(
                text("INSERT INTO subquery_secret VALUES (:value)"),
                {"value": UNGRANTED_VALUE},
            )
    yield "subquery_secret"
    with get_example_database().get_sqla_engine() as engine:
        with engine.begin() as conn:
            conn.execute(text("DROP TABLE subquery_secret"))


@pytest.fixture
def secret_dataset(secret_table: str) -> Iterator[SqlaTable]:
    """A dataset over ``secret_table`` that the reader is not granted."""
    database = get_example_database()
    dataset = SqlaTable(
        table_name=secret_table,
        schema=database.get_default_schema(None),
        database=database,
    )
    db.session.add(dataset)
    db.session.commit()
    dataset_id = dataset.id
    yield dataset
    db.session.delete(db.session.query(SqlaTable).filter_by(id=dataset_id).one())
    db.session.commit()


@pytest.fixture
def reader(physical_dataset: SqlaTable) -> Iterator[str]:
    """A Gamma user granted only ``physical_dataset``."""
    role = security_manager.add_role(USERNAME)
    security_manager.add_permission_role(
        role,
        security_manager.add_permission_view_menu(
            "datasource_access", physical_dataset.perm
        ),
    )
    user = security_manager.add_user(
        USERNAME,
        "first",
        "last",
        "subquery_reader@example.com",
        [security_manager.find_role("Gamma"), role],
        password="general",  # noqa: S106
    )
    db.session.commit()
    yield USERNAME
    db.session.delete(user)
    db.session.delete(role)
    db.session.commit()


def _payload(physical_dataset: SqlaTable, where: str) -> dict[str, Any]:
    return {
        "datasource": {"type": physical_dataset.type, "id": physical_dataset.id},
        "queries": [
            {
                "columns": ["col1"],
                "metrics": [
                    {
                        "expressionType": "SQL",
                        "sqlExpression": "COUNT(*)",
                        "label": "n",
                    }
                ],
                "extras": {"where": where},
            }
        ],
        "result_type": ChartDataResultType.FULL,
        "force": True,
    }


@with_feature_flags(ALLOW_ADHOC_SUBQUERY=True)
@pytest.mark.parametrize(
    "where,status_code",
    [
        ("col1 IN (SELECT col1 FROM physical_dataset)", 200),
        ("col2 <> (SELECT secret FROM subquery_secret)", 403),
        ("col2 <> (SELECT secret FROM public.subquery_secret)", 403),
    ],
    ids=["own-table", "unregistered", "unregistered-qualified"],
)
def test_subquery_tables_checked_for_user(
    test_client: Any,
    login_as: Callable[..., None],
    physical_dataset: SqlaTable,
    secret_table: str,
    reader: str,
    where: str,
    status_code: int,
) -> None:
    login_as(reader)
    rv = test_client.post(CHART_DATA_URI, json=_payload(physical_dataset, where))
    assert rv.status_code == status_code, rv.data
    assert UNGRANTED_VALUE not in rv.get_data(as_text=True)


@with_feature_flags(ALLOW_ADHOC_SUBQUERY=True)
def test_subquery_table_without_dataset_refused_for_admin(
    test_client: Any,
    login_as_admin: None,
    physical_dataset: SqlaTable,
    secret_table: str,
) -> None:
    """Only a dataset carries row level security, so a table without one is
    refused even with access to every database."""
    rv = test_client.post(
        CHART_DATA_URI,
        json=_payload(physical_dataset, "col2 <> (SELECT secret FROM subquery_secret)"),
    )
    assert rv.status_code == 403, rv.data
    assert UNGRANTED_VALUE not in rv.get_data(as_text=True)


@with_feature_flags(ALLOW_ADHOC_SUBQUERY=True)
def test_subquery_dataset_table_allowed_for_admin(
    test_client: Any,
    login_as_admin: None,
    physical_dataset: SqlaTable,
    secret_dataset: SqlaTable,
) -> None:
    rv = test_client.post(
        CHART_DATA_URI,
        json=_payload(physical_dataset, "col2 <> (SELECT secret FROM subquery_secret)"),
    )
    assert rv.status_code == 200, rv.data


@with_feature_flags(ALLOW_ADHOC_SUBQUERY=True)
def test_subquery_result_cached_for_admin_not_served_to_user(
    test_client: Any,
    login_as: Callable[..., None],
    physical_dataset: SqlaTable,
    secret_dataset: SqlaTable,
    reader: str,
) -> None:
    """A cache hit skips building the SQL, where table access is checked."""
    payload = _payload(physical_dataset, "1 = 1")
    payload["force"] = False
    payload["queries"][0]["metrics"] = [
        {
            "expressionType": "SQL",
            "sqlExpression": "MAX((SELECT secret FROM subquery_secret))",
            "label": "m",
        }
    ]
    login_as("admin")
    rv = test_client.post(CHART_DATA_URI, json=payload)
    assert rv.status_code == 200, rv.data
    assert UNGRANTED_VALUE in rv.get_data(as_text=True)

    test_client.get("/logout/", follow_redirects=True)
    login_as(reader)
    rv = test_client.post(CHART_DATA_URI, json=payload)
    # The metric sink reports refusals as invalid queries (400).
    assert rv.status_code in (400, 403), rv.data
    assert "through a dataset you can access" in rv.get_data(as_text=True)
    assert UNGRANTED_VALUE not in rv.get_data(as_text=True)
