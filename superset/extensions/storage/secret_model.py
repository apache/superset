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

"""Private, encrypted extension credentials, separate from browser storage."""

from __future__ import annotations

from uuid import UUID, uuid4

from flask_appbuilder import Model
from sqlalchemy import (
    Boolean,
    Column,
    ForeignKey,
    Integer,
    LargeBinary,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped
from sqlalchemy_utils import UUIDType

from superset.models.helpers import AuditMixinNullable


class ExtensionSecret(AuditMixinNullable, Model):
    """One encrypted JSON secret in an authenticated resource namespace."""

    __tablename__ = "extension_secrets"
    uuid: Mapped[UUID] = Column(UUIDType(binary=True), primary_key=True, default=uuid4)
    extension_id: Mapped[str] = Column(String(255), nullable=False)
    user_fk: Mapped[int] = Column(
        Integer, ForeignKey("ab_user.id", ondelete="CASCADE"), nullable=False
    )
    resource: Mapped[str] = Column(String(36), nullable=False, index=True)
    generation: Mapped[str] = Column(String(36), nullable=False)
    key: Mapped[str] = Column(String(255), nullable=False)
    value: Mapped[bytes] = Column(LargeBinary(length=2**24 - 1), nullable=False)
    authorization_epoch: Mapped[UUID] = Column(
        UUIDType(binary=True), nullable=False, default=uuid4
    )
    is_encrypted: Mapped[bool] = Column(
        Boolean, nullable=False, default=True, server_default="1"
    )
    __table_args__ = (
        UniqueConstraint(
            "extension_id",
            "user_fk",
            "resource",
            "generation",
            "key",
            name="uq_extension_secret_scope",
        ),
    )
