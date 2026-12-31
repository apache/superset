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
"""The schema ``validate_adhoc_subquery`` looks a sub-query's tables up in."""

from unittest.mock import MagicMock, patch

import pytest

from superset.models.helpers import (
    validate_adhoc_subquery,
    validate_stored_expression_at_query_time,
)

SUBQUERY = "(SELECT MAX(amount) FROM orders)"


def _database(default_schema: str | None) -> MagicMock:
    database = MagicMock()
    database.get_default_schema.return_value = default_schema
    return database


@patch("superset.models.helpers.is_feature_enabled", return_value=True)
@patch("superset.models.helpers.apply_rls", return_value=False)
def test_subquery_without_schema_uses_the_default_schema(
    mock_apply_rls: MagicMock,
    mock_is_feature_enabled: MagicMock,
) -> None:
    database = _database("public")

    validate_adhoc_subquery(SUBQUERY, database, "catalog", "", "postgresql")

    database.get_default_schema.assert_called_once_with("catalog")
    assert mock_apply_rls.call_args.args[:3] == (database, "catalog", "public")


@patch("superset.models.helpers.is_feature_enabled", return_value=True)
@patch("superset.models.helpers.apply_rls", return_value=False)
def test_subquery_with_schema_keeps_it(
    mock_apply_rls: MagicMock,
    mock_is_feature_enabled: MagicMock,
) -> None:
    database = _database("public")

    validate_adhoc_subquery(SUBQUERY, database, None, "sales", "postgresql")

    database.get_default_schema.assert_not_called()
    assert mock_apply_rls.call_args.args[:3] == (database, None, "sales")


@patch("superset.models.helpers.is_feature_enabled", return_value=True)
@patch("superset.models.helpers.apply_rls", return_value=False)
def test_subquery_without_any_schema_stays_unqualified(
    mock_apply_rls: MagicMock,
    mock_is_feature_enabled: MagicMock,
) -> None:
    database = _database(None)

    validate_adhoc_subquery(SUBQUERY, database, None, "", "postgresql")

    assert mock_apply_rls.call_args.args[:3] == (database, None, "")


@pytest.mark.parametrize("schema", ["", "sales"])
@patch("superset.models.helpers.apply_rls", return_value=False)
def test_no_subquery_does_not_look_up_the_default_schema(
    mock_apply_rls: MagicMock,
    schema: str,
) -> None:
    database = _database("public")

    assert validate_adhoc_subquery("SUM(amount)", database, None, schema, "postgresql")

    database.get_default_schema.assert_not_called()
    mock_apply_rls.assert_not_called()


@patch("superset.models.helpers.is_feature_enabled", return_value=True)
@patch("superset.models.helpers.apply_rls", return_value=False)
def test_stored_expression_in_schema_less_dataset_uses_the_default_schema(
    mock_apply_rls: MagicMock,
    mock_is_feature_enabled: MagicMock,
) -> None:
    database = _database("public")

    validate_stored_expression_at_query_time(
        SUBQUERY, database, None, None, "postgresql"
    )

    assert mock_apply_rls.call_args.args[:3] == (database, None, "public")
