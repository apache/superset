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
from unittest.mock import MagicMock, patch

from superset.common.query_object import QueryObject


def make_datasource() -> MagicMock:
    datasource = MagicMock()
    datasource.database.db_engine_spec.engine = "postgresql"
    return datasource


def test_raw_clauses_keep_the_sql_as_written_after_validation() -> None:
    where = "(owner = '{{ current_user_email() }}')"
    having = "(SUM(num) > {{ 500 }})"
    query_obj = QueryObject(
        datasource=make_datasource(),
        columns=["owner"],
        metrics=[],
        extras={"where": where, "having": having},
    )
    processor = MagicMock()
    processor.process_template.side_effect = lambda sql, **kwargs: (
        sql.replace("{{ current_user_email() }}", "admin@example.com").replace(
            "{{ 500 }}", "500"
        )
    )

    with patch("superset.jinja_context.get_template_processor", return_value=processor):
        # Validation runs more than once per request; the copy must survive it.
        query_obj.validate()
        query_obj.validate()

    assert query_obj.extras["where"] == "(owner = 'admin@example.com')"
    assert query_obj.extras["having"] == "(SUM(num) > 500)"
    assert query_obj.raw_clauses == {"where": where, "having": having}


def test_raw_clauses_include_deprecated_top_level_clauses() -> None:
    query_obj = QueryObject(
        datasource=make_datasource(),
        columns=["owner"],
        metrics=[],
        where="(owner = 'a')",
    )

    assert query_obj.raw_clauses == {"where": "(owner = 'a')"}


def test_raw_clauses_are_empty_without_custom_sql() -> None:
    query_obj = QueryObject(
        datasource=make_datasource(),
        columns=["owner"],
        metrics=[],
        extras={"time_grain_sqla": "P1D"},
    )

    assert query_obj.raw_clauses == {}
