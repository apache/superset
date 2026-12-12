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

from superset.daos.dataset import DatasetDAO


@pytest.mark.parametrize(
    "dt_format,valid",
    [
        ("epoch_s", True),
        ("epoch_ms", True),
        ("epoch_us", True),
        ("%Y-%m-%dT%H:%M:%S.%f", True),
        ("%d%m%Y", True),
        ("%d/%m/%Y", True),
        ("%m/%d/%Y", True),
        ("%d-%m-%Y %H:%M", True),
        ("2024-01-01", True),
        ("epoch_ns", False),
        ("not a format", False),
        ("%Q", False),
        ("%Y-%m-%d'", False),
    ],
)
def test_validate_python_date_format(dt_format: str, valid: bool) -> None:
    assert DatasetDAO.validate_python_date_format(dt_format) is valid
