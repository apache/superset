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
The second-factor provider contract.

A provider adds a step to sign-in. After the primary authentication succeeds,
the host asks every registered provider what it requires of the user. If one
answers ``VERIFY``, the sign-in is held as pending: the browser is sent to a
code form, and the user is signed in only once ``verify`` accepts a code.

The host calls every method with the extension's context active and with
``flask.g.user`` set to the pending user, so a provider can use its
user-scoped storage. The user is not signed in during these calls.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from enum import Enum
from typing import Literal


class FactorRequirement(Enum):
    """What a provider requires of a user at sign-in."""

    #: Nothing: the user is signed in without this factor.
    NONE = "none"
    #: The user is enrolled and must enter a code before being signed in.
    VERIFY = "verify"
    #: The user is not enrolled yet. The host does not hold the sign-in for
    #: this unless the user's role requires a second factor.
    ENROLL = "enroll"


@dataclass(frozen=True)
class FactorPrompt:
    """How the challenge page asks for the code."""

    #: Text shown above the input, e.g. "Enter the code from your app".
    label: str
    #: The kind of input. Only one-time codes are supported for now.
    input: Literal["code"] = "code"
    #: Expected code length, or ``None`` for a free-length code.
    code_length: int | None = 6
    #: Whether the page offers a "send a new code" button, which calls
    #: ``begin`` again.
    can_resend: bool = False


class SecondFactor(ABC):
    """A second sign-in factor, such as TOTP or an emailed one-time code.

    Register an implementation with
    :func:`superset_core.authentication.decorators.second_factor`. The host
    creates one instance per class, so keep per-user state in storage, not on
    the instance.
    """

    #: Path of a page where the user enrolls, if the provider has one. A
    #: member of an enforced role who is not enrolled is refused sign-in, and
    #: the refusal names this page. Enrolling there needs a signed-in user.
    enroll_page: str | None = None

    @abstractmethod
    def requirement(self, user_id: int) -> FactorRequirement:
        """Return what this factor requires of ``user_id`` at sign-in."""

    @abstractmethod
    def prompt(self, user_id: int) -> FactorPrompt:
        """Return how to ask ``user_id`` for a code."""

    @abstractmethod
    def begin(self, user_id: int) -> None:
        """Start a challenge, e.g. send a code.

        Called once when the sign-in becomes pending, and again on resend
        when the prompt allows it. Providers that need no delivery do nothing.
        """

    @abstractmethod
    def verify(self, user_id: int, code: str) -> bool:
        """Return whether ``code`` is valid for ``user_id``.

        The host limits attempts per pending sign-in and invalid codes per
        user; the provider owns replay protection, and can accept a code once
        with :func:`superset_core.authentication.limits.claim_once`. Codes the
        provider checks itself, outside sign-in, can share the per-user limit
        through :func:`superset_core.authentication.limits.check_failure_limit`.
        """
