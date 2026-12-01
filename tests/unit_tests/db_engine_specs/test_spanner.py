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

from unittest.mock import MagicMock

import pytest


@pytest.mark.parametrize(
    ("schema", "view_name"),
    [
        ("INFORMATION_SCHEMA", "TABLES"),
        ("SPANNER_SYS", "SUPPORTED_OPTIMIZER_VERSIONS"),
    ],
)
def test_spanner_get_system_view_names(schema: str, view_name: str) -> None:
    """Discover built-in views via a query scoped to the selected system schema."""
    from superset.db_engine_specs.spanner import SpannerEngineSpec

    inspector = MagicMock()
    connection = inspector.engine.connect.return_value.__enter__.return_value
    connection.execute.return_value.scalars.return_value = [view_name]

    assert SpannerEngineSpec.get_view_names(MagicMock(), inspector, schema) == {
        view_name,
    }

    connection.execute.assert_called_once()
    statement, params = connection.execute.call_args.args
    assert "FROM INFORMATION_SCHEMA.TABLES" in str(statement)
    assert "table_type = 'VIEW'" in str(statement)
    assert ":schema" in str(statement)
    assert params == {"schema": schema}
    inspector.get_view_names.assert_not_called()


@pytest.mark.parametrize("schema", ["", "analytics"])
def test_spanner_get_user_view_names(schema: str) -> None:
    """Use driver reflection for the default schema and named user schemas."""
    from superset.db_engine_specs.spanner import SpannerEngineSpec

    inspector = MagicMock()
    inspector.get_view_names.return_value = ["user_view"]

    assert SpannerEngineSpec.get_view_names(MagicMock(), inspector, schema) == {
        "user_view",
    }

    inspector.get_view_names.assert_called_once_with(schema)
    inspector.engine.connect.assert_not_called()
