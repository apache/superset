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

"""Regression tests for ASE and SQL Anywhere engine selection."""

import pytest

from superset.db_engine_specs import get_engine_spec
from superset.exceptions import SupersetParseError
from superset.sql.parse import SQLGLOT_DIALECTS, SQLScript


def test_sqlany_keeps_generic_parser() -> None:
    """SQL Anywhere must not inherit ASE's T-SQL parsing or mutation scan."""
    spec = get_engine_spec("sybase_sqlany")
    assert spec.engine == "sybase_sqlany"
    assert SQLGLOT_DIALECTS.get(spec.engine) is None
    sql = "SELECT FIRST col FROM t"
    script = SQLScript(sql, spec.engine)
    assert not script.has_mutation()
    assert script.format() == SQLScript(sql, "base").format()


def test_sqlany_top_keeps_generic_parse_error() -> None:
    """Preserve master's unsupported TOP syntax rather than silently using ASE."""
    spec = get_engine_spec("sybase_sqlany")
    with pytest.raises(SupersetParseError):
        SQLScript("SELECT TOP 1 col FROM t", spec.engine)


def test_ase_engine_still_refuses_nested_writes() -> None:
    """Separating SQL Anywhere must not change the ASE engine's write detection."""
    spec = get_engine_spec("sybase")
    assert spec.engine == "sybase"
    assert SQLScript("BEGIN DELETE FROM t END", spec.engine).has_mutation()
    assert not SQLScript("SELECT TOP 1 col FROM t", spec.engine).has_mutation()
