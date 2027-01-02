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
Second-factor registration decorator for Superset.

Usage:
    from superset_core.authentication.decorators import second_factor
    from superset_core.authentication.types import SecondFactor

    @second_factor(id="totp", name="Authenticator app")
    class TotpFactor(SecondFactor):
        ...
"""

from __future__ import annotations

from typing import Callable, TypeVar

# Type variable for decorated second-factor classes
T = TypeVar("T")


def second_factor(
    id: str,
    name: str,
    description: str | None = None,
) -> Callable[[T], T]:
    """
    Decorator to register a second sign-in factor.

    The host creates one instance of the class and calls it during sign-in.
    Extension registrations are namespaced by publisher and name, so ids only
    need to be unique within one extension.

    Host implementations will replace this function during initialization
    with a concrete implementation providing actual functionality.

    Args:
        id: Factor identifier within the extension (e.g., "totp").
        name: Human-readable name (e.g., "Authenticator app").
        description: Optional description for documentation and UI.

    Returns:
        The decorated class, registered with the host application.

    Raises:
        NotImplementedError: If called before host implementation is
            initialized.
    """
    raise NotImplementedError(
        "Second factor decorator not initialized. "
        "This decorator should be replaced during Superset startup."
    )
