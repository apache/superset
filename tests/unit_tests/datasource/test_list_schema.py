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
"""Tests for the combined datasource list schemas."""

from __future__ import annotations

from types import SimpleNamespace

from superset.datasource.schemas import DatasetListSchema
from superset.subjects.schemas import SubjectResponseSchema


def _editor() -> SimpleNamespace:
    return SimpleNamespace(
        id=1,
        label="Jane Doe",
        secondary_label="jane.doe@example.com",
        img="/static/avatar.png",
        type=1,
    )


def test_dataset_list_schema_editors_match_dataset_api_columns() -> None:
    """``editors`` carries the same sub-fields the dataset list API returns."""
    from superset.datasets.api import DatasetRestApi

    prefix = "editors."
    list_api_fields = {
        column.removeprefix(prefix)
        for column in DatasetRestApi.list_columns
        if column.startswith(prefix)
    }
    dataset = SimpleNamespace(id=7, editors=[_editor()])

    dumped = DatasetListSchema(only=("id", "editors")).dump(dataset)

    assert list_api_fields == {"id", "label", "type"}
    assert dumped["editors"][0].keys() == list_api_fields
    assert dumped == {
        "id": 7,
        "editors": [{"id": 1, "label": "Jane Doe", "type": 1}],
    }


def test_subject_response_schema_is_unchanged() -> None:
    """Other users of the shared subject schema keep every field."""
    assert SubjectResponseSchema().dump(_editor()) == {
        "id": 1,
        "label": "Jane Doe",
        "secondary_label": "jane.doe@example.com",
        "img": "/static/avatar.png",
        "type": 1,
    }
