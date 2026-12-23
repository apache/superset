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
"""
The role endpoints ``SupersetRoleApi`` overrides are documented from the
override's docstring, so it has to describe the same operation as the
Flask-AppBuilder endpoint it wraps.
"""

from typing import Any

import pytest
from apispec.yaml_utils import load_operations_from_docstring
from flask_appbuilder.security.sqla.apis import RoleApi

from superset.security.manager import SupersetRoleApi


def _operations(endpoint: Any) -> dict[str, Any]:
    return load_operations_from_docstring(endpoint.__doc__)


@pytest.mark.parametrize(
    "endpoint, schema",
    [
        ("update_role_users", "RoleUserPutSchema"),
        ("update_role_groups", "RoleGroupPutSchema"),
    ],
)
def test_role_membership_override_keeps_the_inherited_openapi_docs(
    endpoint: str, schema: str
) -> None:
    """The override documents the request body and responses it inherits."""
    documented = _operations(getattr(SupersetRoleApi, endpoint))

    assert documented["put"]["responses"][200].get("content") == {
        "application/json": {
            "schema": {
                "type": "object",
                "properties": {"result": {"$ref": f"#/components/schemas/{schema}"}},
            }
        }
    }
    assert documented == _operations(getattr(RoleApi, endpoint))
