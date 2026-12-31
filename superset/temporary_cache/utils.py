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
import re
from typing import Any, Optional

SEPARATOR = ";"

# tab_id comes from the query string and becomes part of a cache key. The frontend
# sends an integer, or a shortid/nanoid id when browser storage is unavailable.
TAB_ID_PATTERN = re.compile(r"[A-Za-z0-9_-]{1,64}")


def cache_key(*args: Any) -> str:
    return SEPARATOR.join(str(arg) for arg in args)


def valid_tab_id(tab_id: Optional[str]) -> Optional[str]:
    if tab_id and TAB_ID_PATTERN.fullmatch(tab_id):
        return tab_id
    return None
