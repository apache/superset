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
"""Shared validation for prune-command retention periods."""

from __future__ import annotations

# One hundred years of days. Retentions beyond this are operator error
# (a typo, or a "keep forever" sentinel such as 999999999), not a policy:
# the cutoff arithmetic would overflow ``datetime``'s range, and no row
# can be older than the cap in any case. The soft-delete retention
# window and the version-history retention apply the same cap.
MAX_RETENTION_DAYS: int = 36500


def is_valid_retention_days(value: object) -> bool:
    """
    Return whether ``value`` is a usable retention period in days.

    A valid retention is an integer day count within
    ``[0, MAX_RETENTION_DAYS]``. ``bool`` is rejected even though it is an
    ``int`` subclass, and non-integers (``None`` from a beat schedule
    missing the kwarg, strings, floats) are config mistakes, not day
    counts. A negative retention is rejected because it would move the
    prune cutoff into the future and delete rows that were just written.
    """
    return (
        isinstance(value, int)
        and not isinstance(value, bool)
        and 0 <= value <= MAX_RETENTION_DAYS
    )
