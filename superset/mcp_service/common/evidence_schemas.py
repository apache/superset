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

"""Response schemas shared by the MCP data tools to report result evidence."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

FILTER_APPLIED = "applied"
FILTER_REJECTED = "rejected"
FILTER_UNRESOLVED = "unresolved"


class FilterStatus(BaseModel):
    """What the query engine reported for one requested filter.

    ``applied``: the engine reported the filter in the generated query.
    ``rejected``: the engine dropped it (for example, the column is not on the
    datasource or there is no temporal column for a time range).
    ``unresolved``: the engine did not confirm it, or a dataset Jinja template
    consumed it, so the tool cannot verify how it constrained the rows.
    """

    col: str
    op: str
    status: Literal["applied", "rejected", "unresolved"] = Field(...)
    reason: str | None = Field(None, description="Why not applied")


STRICT_FILTERS_DESCRIPTION = (
    "If true, return a FilterNotApplied error instead of rows unless the "
    "engine applied every filter. Use for reporting."
)
