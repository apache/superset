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

import pytest

from superset.commands.security.exceptions import RolesNotFoundError
from superset.commands.security.export_roles import ExportRolesCommand


def test_role_deleted_after_validation_is_reported(app_context: None) -> None:
    """A role missing from the loaded rows is a 404, not a partial export."""
    command = ExportRolesCommand([1, 2])
    role = MagicMock()
    role.id = 1

    with (
        patch.object(ExportRolesCommand, "validate"),
        patch.object(ExportRolesCommand, "_load_roles", return_value=[role]),
        pytest.raises(RolesNotFoundError),
    ):
        command.run()
