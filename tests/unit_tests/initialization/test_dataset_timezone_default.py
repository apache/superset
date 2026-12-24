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
"""Superset does not start with an unusable ``DATASET_TIMEZONE_DEFAULT``."""

import pytest

from superset.initialization import SupersetAppInitializer


def _check(config: dict[str, object]) -> None:
    initializer = object.__new__(SupersetAppInitializer)
    initializer.config = config
    initializer.check_dataset_timezone_default()


@pytest.mark.parametrize("value", [None, "", "UTC", "Europe/Berlin"])
def test_a_usable_default_is_accepted(value: str | None) -> None:
    _check({"DATASET_TIMEZONE_DEFAULT": value})
    _check({})


@pytest.mark.parametrize("value", ["Not/AZone", "/x", "America", " ", 3, ["UTC"]])
def test_an_unusable_default_is_named_in_the_error(value: object) -> None:
    with pytest.raises(ValueError, match="DATASET_TIMEZONE_DEFAULT") as error:
        _check({"DATASET_TIMEZONE_DEFAULT": value})
    assert repr(value) in str(error.value)
