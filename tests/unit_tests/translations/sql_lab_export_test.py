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
from pathlib import Path

import pytest
from babel.messages.pofile import read_po

from superset.exceptions import SupersetErrorException
from superset.sqllab.utils import validate_export_sql


def test_tsql_export_error_is_translatable() -> None:
    """The export error shown for unparseable T-SQL must reach translators."""
    with pytest.raises(SupersetErrorException) as exc:
        validate_export_sql("SELECT (", "mssql")

    message = exc.value.error.message
    assert "T-SQL" in message
    template = (
        Path(__file__).resolve().parents[3] / "superset/translations/messages.pot"
    )
    with template.open("rb") as pot:
        assert message in read_po(pot)
