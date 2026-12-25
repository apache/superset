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
from flask_appbuilder import Model
from sqlalchemy import (
    Column,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)

from superset.extensions import encrypted_field_factory


class UserTotp(Model):
    """A user's authenticator app (TOTP) enrollment, see ``superset.security.totp``.

    The row exists from the first enrollment attempt on. The user is enrolled
    once ``secret`` is set; until then only the pending secret is.
    """

    __tablename__ = "user_totp"
    __table_args__ = (UniqueConstraint("user_id", name="uq_user_totp_user_id"),)
    id = Column(Integer, primary_key=True)
    user_id = Column(
        Integer, ForeignKey("ab_user.id", ondelete="CASCADE"), nullable=False
    )
    secret = Column(encrypted_field_factory.create(String(256)), nullable=True)
    # The time step of the last accepted code; older or equal steps are refused.
    last_step = Column(Integer, nullable=False, default=0)
    # JSON list of the unused recovery codes' password hashes.
    recovery_codes = Column(Text, nullable=True)
    pending_secret = Column(encrypted_field_factory.create(String(256)), nullable=True)
    pending_expires_on = Column(DateTime, nullable=True)
