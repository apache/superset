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
"""Backfill passwords for credential-less accounts.

Accounts created through Flask-AppBuilder without a password -- the paths it
owns, such as ``auth_user_oauth`` -- are stored with a hash of the empty
string. That hash validates against a blank password, so such an account can be
signed into through any reachable DB login form. The companion change to
``SupersetSecurityManager.add_user`` prevents new accounts from being created
this way; this migration repairs the accounts that already exist.

The stored hash is salted, so blank-password rows share no constant value and
cannot be selected in SQL. Each row that carries a hash must therefore be
verified against the empty string individually; rows with no stored hash
(``NULL`` or empty) cannot match and are filtered out up front to limit the
cost of that per-row check. Matching rows are rewritten with a high-entropy
value, leaving the account with no usable DB credential.

Revision ID: d8b11b8e1abb
Revises: c4a7e9d21f08
Create Date: 2026-12-02 00:00:00.000000

"""

import logging
import secrets

from alembic import op
from sqlalchemy import Column, Integer, String
from sqlalchemy.orm import declarative_base, Session
from werkzeug.security import check_password_hash, generate_password_hash

from superset.migrations.shared.utils import paginated_update

# revision identifiers, used by Alembic.
revision = "d8b11b8e1abb"
down_revision = "c4a7e9d21f08"

logger = logging.getLogger("alembic.env")

Base = declarative_base()


class User(Base):
    __tablename__ = "ab_user"

    id = Column(Integer, primary_key=True)
    password = Column(String(256))


def upgrade():
    bind = op.get_bind()
    session = Session(bind=bind)

    # Rows with no stored hash can never match and don't need the (deliberately
    # expensive) verification below, so narrow the set in SQL first. Everything
    # that does carry a hash still has to be checked one row at a time, because
    # the empty-string hash is salted and has no constant form to match on.
    query = (
        session.query(User)
        .filter(User.password.isnot(None))
        .filter(User.password != "")
    )

    for user in paginated_update(query):
        if check_password_hash(user.password, ""):
            user.password = generate_password_hash(secrets.token_urlsafe(48))


def downgrade():
    # Irreversible by design: restoring a blank-password credential would
    # reintroduce the exposure this migration closes.
    pass
