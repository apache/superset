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

from superset.temporary_cache.utils import valid_tab_id


@pytest.mark.parametrize(
    "tab_id",
    ["1", "42", "V1StGXR8_Z5jdHi6B-myT", "a" * 64],
)
def test_valid_tab_id_accepts_frontend_formats(tab_id: str) -> None:
    """Integer ids and the nanoid fallback the frontend sends are kept as-is."""
    assert valid_tab_id(tab_id) == tab_id


@pytest.mark.parametrize(
    "tab_id",
    [None, "", "not/valid", "1 2", "1\n2", "1\r\n2", "a;b", "a" * 65],
)
def test_valid_tab_id_rejects_other_values(tab_id: str | None) -> None:
    """Anything outside the id character set is treated as no tab_id."""
    assert valid_tab_id(tab_id) is None
