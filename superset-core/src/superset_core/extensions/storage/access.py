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

"""How much of a shared storage entry the frontend storage REST routes serve.

The frontend `.shared` accessors reach Tier 2 and Tier 3 storage through the
host's storage REST routes. Two settings decide what those routes serve for a
shared entry, and the narrower one wins:

* the extension's cap, `frontendSharedStorage.access` in `extension.json`;
* the entry's own `frontend_access`, set with `PersistentSetOptions` or
  `EphemeralSetOptions` when the extension's backend writes it.

Entries the backend writes default to `"none"`, so they stay with the
backend unless it opts them in.
"""

from typing import Literal

#: `"none"`: not served over REST. `"read"`: get and list only.
#: `"readwrite"`: get, list, set and remove.
FrontendAccess = Literal["none", "read", "readwrite"]

#: Every level, narrowest first.
FRONTEND_ACCESS_LEVELS: tuple[FrontendAccess, ...] = ("none", "read", "readwrite")
