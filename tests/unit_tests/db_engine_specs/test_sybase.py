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

from pytest_mock import MockerFixture
from sqlalchemy import column
from sqlalchemy.dialects import mssql


def test_identifier_quote_uses_square_brackets() -> None:
    """SAP ASE's `quoted_identifier` option defaults to OFF, so double quotes
    aren't safe for autocomplete-inserted identifiers. Square brackets work
    unconditionally, so SybaseEngineSpec keeps the MssqlEngineSpec default."""
    from superset.db_engine_specs.sybase import SybaseEngineSpec

    assert SybaseEngineSpec.get_public_information()["identifier_quote"] == {
        "start": "[",
        "end": "]",
        "escape_by_doubling": True,
    }


def test_generate_yaml_docs_keeps_ase_and_sqlany_separate(
    mocker: MockerFixture,
) -> None:
    """SQL Anywhere must not overwrite ASE's documentation or inherit its metadata."""
    from superset.db_engine_specs.lib import generate_yaml_docs
    from superset.db_engine_specs.sybase import SQLAnywhereEngineSpec, SybaseEngineSpec

    mocker.patch(
        "superset.db_engine_specs.lib.load_engine_specs",
        return_value=[SybaseEngineSpec, SQLAnywhereEngineSpec],
    )

    docs = generate_yaml_docs()

    assert docs["SAP Sybase"]["engine"] == "sybase"
    for key, value in SybaseEngineSpec.metadata.items():
        assert docs["SAP Sybase"]["documentation"][key] == value
    assert docs["SAP SQL Anywhere"]["engine"] == "sybase_sqlany"
    for key, value in SQLAnywhereEngineSpec.metadata.items():
        assert docs["SAP SQL Anywhere"]["documentation"][key] == value
    assert SQLAnywhereEngineSpec.metadata is not SybaseEngineSpec.metadata
    assert "SQL Anywhere" in docs["SAP SQL Anywhere"]["documentation"]["description"]
    assert docs["SAP SQL Anywhere"]["documentation"]["connection_string"].startswith(
        "sybase_sqlany+"
    )


def test_epoch_subsecond_templates_keep_the_generic_form() -> None:
    """SAP ASE and SQL Anywhere have no DATETIME2 type, so the SQL Server
    sub-second epoch templates cannot run there; Sybase keeps the generic
    division template it had before those overrides existed."""
    from superset.db_engine_specs.sybase import SybaseEngineSpec

    assert (
        SybaseEngineSpec.epoch_ms_to_dttm()
        == "dateadd(S, (({col})/1000), '1970-01-01')"
    )
    assert (
        SybaseEngineSpec.epoch_us_to_dttm()
        == "dateadd(S, (((({col})/1000))/1000), '1970-01-01')"
    )


def test_timestamp_stays_temporal_but_rowversion_does_not() -> None:
    """This spec serves SAP ASE, where `timestamp` is a binary(8) version
    stamp, and SQL Anywhere (the `sybase_sqlany` alias), where `timestamp`
    is a real datetime. The type name alone cannot tell the two apart, so
    `timestamp` keeps its temporal classification here rather than breaking
    SQL Anywhere datasets; `rowversion` is binary in every T-SQL dialect
    that has it, so it is never temporal."""
    from superset.db_engine_specs.sybase import SybaseEngineSpec
    from superset.utils.core import GenericDataType

    timestamp_spec = SybaseEngineSpec.get_column_spec("TIMESTAMP")
    assert timestamp_spec is not None
    assert timestamp_spec.generic_type == GenericDataType.TEMPORAL
    assert timestamp_spec.is_dttm is True

    rowversion_spec = SybaseEngineSpec.get_column_spec("ROWVERSION")
    assert rowversion_spec is not None
    assert rowversion_spec.generic_type == GenericDataType.STRING
    assert rowversion_spec.is_dttm is False


def test_string_filter_has_no_n_prefix() -> None:
    """The N prefix for non-ASCII text is only for SQL Server."""
    from superset.db_engine_specs.sybase import SybaseEngineSpec

    sqla_column_type = SybaseEngineSpec.get_column_types("STRING")
    assert sqla_column_type is not None
    clause = column("col", type_=sqla_column_type[0]) == "東京"

    assert (
        str(
            clause.compile(
                dialect=mssql.dialect(), compile_kwargs={"literal_binds": True}
            )
        )
        == "col = '東京'"
    )
