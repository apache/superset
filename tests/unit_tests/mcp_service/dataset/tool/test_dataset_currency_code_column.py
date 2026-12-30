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

"""The dataset currency column through the MCP tools, against real rows."""

from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, Mock, patch

import pytest
from fastmcp import Client
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from superset.mcp_service.app import mcp
from superset.utils import json


@pytest.fixture
def session_engine() -> Engine:
    """Share one connection with the threads the tools run in."""
    return create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )


@pytest.fixture(autouse=True)
def mock_auth() -> Iterator[MagicMock]:
    """Mock authentication for all tests."""
    with patch("superset.mcp_service.auth.get_user_from_request") as mock_get_user:
        mock_get_user.return_value = Mock(id=1, username="admin")
        yield mock_get_user


@pytest.mark.asyncio
async def test_virtual_dataset_currency_code_column_round_trip(
    session: Session, tmp_path: Path
) -> None:
    """The currency column is stored on create, returned and updated, and an
    unknown one, or one that cannot be saved, neither fails the creation nor is
    stored."""
    from superset.connectors.sqla.models import SqlaTable
    from superset.daos.database import DatabaseDAO
    from superset.daos.dataset import DatasetDAO
    from superset.models.core import Database

    Database.metadata.create_all(session.bind)
    database = Database(
        database_name="mcp_currency_code_column",
        sqlalchemy_uri=f"sqlite:///{tmp_path}/currency.db",
    )
    session.add(database)
    session.commit()
    database_id = database.id

    async def call(client: Client, tool: str, **request: Any) -> dict[str, Any]:
        result = await client.call_tool(tool, {"request": request})
        return json.loads(result.content[0].text)

    with (
        patch.object(DatasetDAO, "base_filter", None),
        patch.object(DatabaseDAO, "base_filter", None),
        patch("superset.security.SupersetSecurityManager.is_admin", return_value=True),
        patch("superset.security.SupersetSecurityManager.raise_for_access"),
        patch("superset.security.SupersetSecurityManager.raise_for_editorship"),
        patch(
            "superset.mcp_service.dataset.tool.get_dataset_info."
            "user_can_view_data_model_metadata",
            return_value=True,
        ),
        patch(
            "superset.mcp_service.utils.url_utils.get_superset_base_url",
            return_value="http://localhost:8088",
        ),
    ):
        async with Client(mcp) as client:
            created = await call(
                client,
                "create_virtual_dataset",
                database_id=database_id,
                sql="SELECT 1 AS amount, 'USD' AS currency, 'EUR' AS paid_in",
                dataset_name="payments",
                currency_code_column="currency",
                metrics=[{"metric_name": "total", "expression": "SUM(amount)"}],
            )
            unknown = await call(
                client,
                "create_virtual_dataset",
                database_id=database_id,
                sql="SELECT 1 AS amount",
                dataset_name="payments_without_currency",
                currency_code_column="missing",
            )
            calculated = await call(
                client,
                "create_virtual_dataset",
                database_id=database_id,
                sql="SELECT 1 AS amount",
                dataset_name="payments_calculated_currency",
                currency_code_column="currency",
                calculated_columns=[{"column_name": "currency", "expression": "'USD'"}],
            )
            with patch.object(DatasetDAO, "update", side_effect=SQLAlchemyError()):
                unsaved = await call(
                    client,
                    "create_virtual_dataset",
                    database_id=database_id,
                    sql="SELECT 1 AS amount, 'USD' AS currency",
                    dataset_name="payments_currency_not_saved",
                    currency_code_column="currency",
                )
            info = await call(client, "get_dataset_info", identifier=created["id"])
            updated = await call(
                client,
                "update_dataset",
                dataset_id=created["id"],
                currency_code_column="paid_in",
            )

    assert created["error"] is None
    assert created["warnings"] == []
    assert info["currency_code_column"] == "currency"
    assert "total" in {metric["metric_name"] for metric in info["metrics"]}
    assert unknown["error"] is None
    assert "currency_code_column was not set" in unknown["warnings"][0]
    assert calculated["warnings"] == []
    assert unsaved["error"] is None
    assert unsaved["id"] is not None
    assert "currency_code_column was not set" in unsaved["warnings"][0]
    assert updated["error"] is None

    session.expire_all()
    stored = {
        dataset.table_name: dataset.currency_code_column
        for dataset in session.query(SqlaTable)
    }
    assert stored == {
        "payments": "paid_in",
        "payments_without_currency": None,
        "payments_calculated_currency": "currency",
        "payments_currency_not_saved": None,
    }
