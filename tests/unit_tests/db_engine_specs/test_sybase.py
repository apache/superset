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
