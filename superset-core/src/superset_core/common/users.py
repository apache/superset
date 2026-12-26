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
User API for superset-core.

Provides dependency-injected functions that will be replaced by host
implementations during initialization.

Usage:
    from superset_core.common.users import as_user

    with as_user(user_id):
        ...
"""

from contextlib import AbstractContextManager


def as_user(user_id: int) -> AbstractContextManager[None]:
    """
    Run the enclosed block as the given user, with that user's permissions.

    Background tasks use this because the task framework does not set a user.

    :param user_id: The ID of the user to act as: the requester's ID, recorded
        server-side when the request is made. Never pass a client-supplied value.
    :returns: A context manager that restores the previous user on exit.
    :raises ValueError: On entry, if no user has the given ID or the user is
        inactive.
    """
    raise NotImplementedError("Function will be replaced during initialization")
