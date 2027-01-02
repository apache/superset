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

"""Keep migrated OAuth storage compatible with the encryption adapter."""

from importlib import import_module

import pytest
from flask import Flask
from pytest_mock import MockerFixture
from sqlalchemy import Column
from sqlalchemy.dialects import mysql, postgresql, sqlite
from sqlalchemy.engine import Dialect

from superset.semantic_layers.drafts import SemanticLayerDraft
from superset.semantic_layers.oauth2_client import OAuth2Attempt


@pytest.mark.parametrize(
    "dialect", [postgresql.dialect(), mysql.dialect(), sqlite.dialect()]
)
@pytest.mark.parametrize(
    "model_column",
    [SemanticLayerDraft.__table__.c.configuration, OAuth2Attempt.__table__.c.payload],
)
def test_migrated_encrypted_columns_match_models(
    app: Flask, mocker: MockerFixture, dialect: Dialect, model_column: Column
) -> None:
    """Text storage can hide binary-adapter mismatches in SQLite-only tests."""
    migration = import_module(
        "superset.migrations.versions."
        "2026-12-03_00-00_4c8f2a1d9b73_add_extension_secrets"
    )
    create_table = mocker.patch.object(migration, "create_table")
    mocker.patch.object(migration, "create_index")
    mocker.patch.object(migration, "add_columns")
    operation = mocker.patch.object(migration, "op")
    operation.get_bind.return_value.execute.return_value.scalars.return_value = []

    with app.app_context():
        migration.upgrade()

    table_call = next(
        call
        for call in create_table.call_args_list
        if call.args[0] == model_column.table.name
    )
    migrated_column = next(
        column
        for column in table_call.args[1:]
        if isinstance(column, Column) and column.name == model_column.name
    )
    assert migrated_column.type.compile(dialect=dialect) == model_column.type.compile(
        dialect=dialect
    )
