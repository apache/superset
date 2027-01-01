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
"""Unit tests for ExportSavedQueriesCommand file naming."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from superset.commands.query.export import ExportSavedQueriesCommand


def _saved_query(**overrides: Any) -> Any:
    values: dict[str, Any] = {
        "id": 1,
        "label": "Daily revenue",
        "schema": "public",
        "catalog": None,
        "database": SimpleNamespace(id=7, database_name="examples"),
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def test_file_name_includes_query_and_database_ids() -> None:
    assert (
        ExportSavedQueriesCommand._file_name(_saved_query())
        == "queries/examples_7/public/Daily_revenue_1.yaml"
    )


@pytest.mark.parametrize(
    "overrides",
    [
        {"id": 2},
        {"id": 3, "label": "Daily revenue!"},
        {"id": 4, "catalog": "cat_a"},
        {"id": 5, "catalog": "cat_b"},
    ],
)
def test_file_names_do_not_collide(overrides: dict[str, Any]) -> None:
    """Queries that slugify alike must not share an export path.

    The export drivers de-duplicate on file name, so a shared path means
    every query after the first is silently dropped from the bundle.
    """
    first = ExportSavedQueriesCommand._file_name(_saved_query())
    other = ExportSavedQueriesCommand._file_name(_saved_query(**overrides))
    assert other != first


def test_file_name_without_schema() -> None:
    assert (
        ExportSavedQueriesCommand._file_name(_saved_query(schema=None))
        == "queries/examples_7/Daily_revenue_1.yaml"
    )


@pytest.mark.parametrize("label", [None, "", "!!!"])
def test_file_name_with_unusable_label(label: str | None) -> None:
    assert (
        ExportSavedQueriesCommand._file_name(_saved_query(label=label))
        == "queries/examples_7/public/1.yaml"
    )


def test_file_name_truncates_long_label() -> None:
    file_name = ExportSavedQueriesCommand._file_name(_saved_query(label="x" * 256))
    assert len(file_name.rsplit("/", 1)[-1]) <= 128 + len(".yaml")
    assert file_name.endswith("_1.yaml")


def test_file_name_with_unusable_database_and_schema_names() -> None:
    file_name = ExportSavedQueriesCommand._file_name(
        _saved_query(
            schema="日本語",
            database=SimpleNamespace(id=7, database_name="日本語"),
        )
    )
    assert "//" not in file_name
    assert file_name.startswith("queries/7/")
    assert file_name.endswith("/Daily_revenue_1.yaml")
