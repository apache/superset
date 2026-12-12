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
"""Built-in authenticator app (TOTP, RFC 6238) second sign-in factor.

Enabled with ``AUTH_SECOND_FACTOR_TOTP``, which registers ``TotpFactor`` with
``superset.security.second_factor`` and the enrollment API
(``superset.security.api.TotpRestApi``).

- A code is accepted for the current 30-second step and one step either
  side, and only for a step newer than the last accepted one (no replay).
- 10 single-use recovery codes are stored as password hashes.
- A secret handed out by ``start`` stays pending for 10 minutes, until
  ``confirm`` proves the app has it. ``start`` and ``confirm`` refuse an
  enrolled user, so a secret cannot be replaced without a code.
- Accepting a code is a compare-and-set on the user's row, so two requests
  with the same code cannot both pass.
- A user is enrolled when their row has a secret, decided without decrypting
  it: an unreadable secret fails every code instead of dropping the factor.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
import struct
import time
from datetime import datetime, timedelta
from typing import Any, Optional
from urllib.parse import quote, urlencode

from flask import current_app
from flask_babel import gettext as __
from superset_core.authentication.types import (
    FactorPrompt,
    FactorRequirement,
    SecondFactor,
)
from werkzeug.security import check_password_hash, generate_password_hash

from superset.extensions import db
from superset.models.user_totp import UserTotp
from superset.utils import json

FACTOR_ID = "totp"
DIGITS = 6
STEP_SECONDS = 30
PENDING_TTL = timedelta(minutes=10)
RECOVERY_CODE_COUNT = 10
RECOVERY_CODE_DIGITS = 12
ENROLL_PAGE = "/user_info/"

_RECOVERY_CODE = re.compile(rf"\d{{{RECOVERY_CODE_DIGITS}}}")


class AlreadyEnrolledError(Exception):
    """Raised by ``start`` and ``confirm`` for a user who is enrolled."""


def hotp(key: bytes, counter: int, digits: int = DIGITS) -> str:
    """RFC 4226 HOTP with HMAC-SHA1."""
    mac = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = mac[-1] & 0x0F
    value = struct.unpack(">I", mac[offset : offset + 4])[0] & 0x7FFFFFFF
    return str(value % 10**digits).zfill(digits)


def _current_step() -> int:
    return int(time.time() // STEP_SECONDS)


def match_step(secret: str, code: str) -> Optional[int]:
    """The time step, within one step of now, whose code is ``code``."""
    if len(code) != DIGITS or not (code.isascii() and code.isdigit()):
        return None
    key = base64.b32decode(secret)
    now = _current_step()
    for step in (now - 1, now, now + 1):
        if hmac.compare_digest(hotp(key, step), code):
            return step
    return None


def _normalize(code: str) -> str:
    return code.strip().replace(" ", "").replace("-", "")


def _record(user_id: int) -> Optional[UserTotp]:
    return db.session.query(UserTotp).filter_by(user_id=user_id).one_or_none()


def is_enrolled(user_id: int) -> bool:
    """Whether the user has a secret, without decrypting it."""
    return (
        db.session.query(UserTotp.id)
        .filter(UserTotp.user_id == user_id, UserTotp.secret.isnot(None))
        .first()
        is not None
    )


def check_code(user_id: int, code: str) -> bool:
    """Accept a TOTP code newer than the last one used, or an unused recovery
    code, and burn it with a compare-and-set, committed here."""
    record = _record(user_id)
    if record is None or record.secret is None:
        return False
    code = _normalize(code)
    # Pinned to the row read: a reset and re-enrollment meanwhile is a new row.
    query = db.session.query(UserTotp).filter(UserTotp.id == record.id)
    step = match_step(str(record.secret), code)
    if step is not None:
        updated = query.filter(UserTotp.last_step < step).update(
            {"last_step": step}, synchronize_session=False
        )
    elif _RECOVERY_CODE.fullmatch(code):
        hashes: list[str] = json.loads(str(record.recovery_codes or "[]"))
        remaining = [h for h in hashes if not check_password_hash(h, code)]
        if len(remaining) == len(hashes):
            return False
        updated = query.filter(UserTotp.recovery_codes == record.recovery_codes).update(
            {"recovery_codes": json.dumps(remaining)}, synchronize_session=False
        )
    else:
        return False
    db.session.commit()  # pylint: disable=consider-using-transaction
    return updated == 1


def status(user_id: int) -> dict[str, Any]:
    row = (
        db.session.query(UserTotp.recovery_codes)
        .filter(UserTotp.user_id == user_id, UserTotp.secret.isnot(None))
        .first()
    )
    if row is None:
        return {"enrolled": False}
    return {"enrolled": True, "recovery_codes_left": len(json.loads(row[0] or "[]"))}


def start(user_id: int, username: str) -> dict[str, str]:
    """Create a secret, kept pending until ``confirm``."""
    if is_enrolled(user_id):
        raise AlreadyEnrolledError
    secret = base64.b32encode(secrets.token_bytes(20)).decode()
    pending = {
        "pending_secret": secret,
        "pending_expires_on": datetime.now() + PENDING_TTL,
    }
    # Only a row that is not enrolled; a concurrent confirm wins.
    updated = (
        db.session.query(UserTotp)
        .filter(UserTotp.user_id == user_id, UserTotp.secret.is_(None))
        .update(pending, synchronize_session=False)
    )
    if not updated:
        db.session.add(UserTotp(user_id=user_id, last_step=0, **pending))
    db.session.commit()  # pylint: disable=consider-using-transaction
    issuer = current_app.config["APP_NAME"]
    uri = f"otpauth://totp/{quote(issuer)}:{quote(username)}?" + urlencode(
        {"secret": secret, "issuer": issuer}
    )
    return {"secret": secret, "otpauth_uri": uri}


def confirm(user_id: int, code: str) -> Optional[list[str]]:
    """Enroll the pending secret once ``code`` matches it.

    Returns the recovery codes, which are stored hashed and never shown
    again, or ``None`` when the code or the pending secret is not valid.
    """
    if is_enrolled(user_id):
        raise AlreadyEnrolledError
    record = _record(user_id)
    if (
        record is None
        or record.pending_secret is None
        or record.pending_expires_on is None
        or record.pending_expires_on < datetime.now()
    ):
        return None
    step = match_step(str(record.pending_secret), _normalize(code))
    if step is None:
        return None
    codes = [
        "".join(secrets.choice("0123456789") for _ in range(RECOVERY_CODE_DIGITS))
        for _ in range(RECOVERY_CODE_COUNT)
    ]
    # Only from a row that is still not enrolled, so two confirms cannot
    # both hand out recovery codes.
    updated = (
        db.session.query(UserTotp)
        .filter(UserTotp.user_id == user_id, UserTotp.secret.is_(None))
        .update(
            {
                "secret": record.pending_secret,
                "last_step": step,
                "recovery_codes": json.dumps(
                    [generate_password_hash(c) for c in codes]
                ),
                "pending_secret": None,
                "pending_expires_on": None,
            },
            synchronize_session=False,
        )
    )
    db.session.commit()  # pylint: disable=consider-using-transaction
    if updated != 1:
        raise AlreadyEnrolledError
    return ["-".join(c[i : i + 4] for i in range(0, len(c), 4)) for c in codes]


def disable(user_id: int, code: str) -> bool:
    """Remove the enrollment once ``code`` passes ``check_code``."""
    if not check_code(user_id, code):
        return False
    reset(user_id)
    return True


def reset(user_id: int) -> None:
    """Remove the user's enrollment and any pending secret."""
    db.session.query(UserTotp).filter(UserTotp.user_id == user_id).delete(
        synchronize_session=False
    )
    db.session.commit()  # pylint: disable=consider-using-transaction


class TotpFactor(SecondFactor):
    """The authenticator app factor, registered when ``AUTH_SECOND_FACTOR_TOTP``
    is on."""

    enroll_page = ENROLL_PAGE

    def requirement(self, user_id: int) -> FactorRequirement:
        if is_enrolled(user_id):
            return FactorRequirement.VERIFY
        return FactorRequirement.ENROLL

    def prompt(self, user_id: int) -> FactorPrompt:
        # No fixed length: a recovery code is longer than a TOTP code.
        return FactorPrompt(
            label=__("Enter the code from your authenticator app, or a recovery code"),
            code_length=None,
            can_resend=False,
        )

    def begin(self, user_id: int) -> None:
        pass

    def verify(self, user_id: int, code: str) -> bool:
        return check_code(user_id, code)


def register_totp_factor() -> None:
    """Register ``TotpFactor`` as a second factor."""
    # pylint: disable=import-outside-toplevel
    from superset.security.second_factor import second_factor_impl

    second_factor_impl(id=FACTOR_ID, name="Authenticator app")(TotpFactor)
