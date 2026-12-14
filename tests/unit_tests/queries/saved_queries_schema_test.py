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
import pytest
from marshmallow import fields, Schema, ValidationError

from superset.queries.saved_queries.schemas import validate_label


@pytest.mark.parametrize("value", ["", "   ", "\t\n", None])
def test_validate_label_rejects_blank(value: str | None) -> None:
    with pytest.raises(ValidationError):
        validate_label(value)


@pytest.mark.parametrize("value", ["my query", "  padded  "])
def test_validate_label_accepts_non_blank(value: str) -> None:
    # Should not raise for labels containing non-whitespace characters.
    validate_label(value)


def test_validate_label_error_is_a_single_message() -> None:
    # Mirrors SavedQueryRestApi.validators_columns: the label validator runs as a
    # field validator, where a bare lazy string is split into characters.
    schema = Schema.from_dict({"label": fields.String(validate=validate_label)})()
    assert schema.validate({"label": "   "}) == {"label": ["Label must not be empty."]}
