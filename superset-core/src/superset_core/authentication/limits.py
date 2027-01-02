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
The host's per-user limit on invalid second-factor codes.

Usage:
    from superset_core.authentication.limits import check_failure_limit

    passed = check_failure_limit(user_id, lambda: disable_factor(code))
    if passed is None:
        ...  # locked: too many invalid codes
    elif not passed:
        ...  # invalid code, counted against the limit
"""

from __future__ import annotations

from typing import Callable


def check_failure_limit(user_id: int, check: Callable[[], bool]) -> bool | None:
    """
    Run a provider's own code check against the sign-in failure limit.

    A code a provider checks outside sign-in, such as before disabling the
    factor, then shares the per-user limit and lock that sign-in uses. The
    failure is counted before ``check`` runs, so parallel checks cannot
    overshoot the limit, and given back only when ``check`` returns ``True``.
    Any other result, or an exception, stays counted and is audited; the
    exception propagates. Treat any return value other than ``True`` as a
    refusal.

    Import it from this module, not from ``superset_core.authentication``:
    the host replaces it here during initialization.

    The counting commits the current database transaction, so call it before
    staging other writes. What a failed ``check`` staged is rolled back.

    Host implementations will replace this function during initialization
    with a concrete implementation providing actual functionality.

    Args:
        user_id: The user whose code is checked.
        check: Checks the code; returns whether it is valid.

    Returns:
        ``None`` without calling ``check`` when the user is locked, otherwise
        what ``check`` returned.

    Raises:
        NotImplementedError: If called before host implementation is
            initialized.
    """
    raise NotImplementedError("Function will be replaced during initialization")
