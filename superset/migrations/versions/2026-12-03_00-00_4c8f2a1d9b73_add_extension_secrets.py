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

"""Create private OAuth credentials and configuration drafts.

Revision ID: 4c8f2a1d9b73
Revises: 8e42487476ee, c74a534819bf
Create Date: 2026-12-03 00:00:00.000000
"""

from uuid import uuid4

import sqlalchemy as sa
from alembic import op
from sqlalchemy_utils import UUIDType
from sqlalchemy_utils.types.json import JSONType

from superset.extensions import encrypted_field_factory
from superset.migrations.shared.utils import (
    add_columns,
    create_index,
    create_table,
    drop_columns,
    drop_table,
)

revision = "4c8f2a1d9b73"
down_revision = ("8e42487476ee", "c74a534819bf")


def _audit_columns() -> list[sa.Column]:
    """Match the nullable audit fields without importing runtime models."""
    return [
        sa.Column("created_on", sa.DateTime),
        sa.Column("changed_on", sa.DateTime),
        sa.Column("created_by_fk", sa.Integer, sa.ForeignKey("ab_user.id")),
        sa.Column("changed_by_fk", sa.Integer, sa.ForeignKey("ab_user.id")),
    ]


def upgrade() -> None:
    """Add isolated storage without rebuilding the persistent-storage table."""
    create_table(
        "extension_secrets",
        sa.Column("uuid", UUIDType(binary=True), primary_key=True),
        sa.Column("extension_id", sa.String(255), nullable=False),
        sa.Column(
            "user_fk",
            sa.Integer,
            sa.ForeignKey("ab_user.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("resource", sa.String(36), nullable=False),
        sa.Column("generation", sa.String(36), nullable=False),
        sa.Column("key", sa.String(255), nullable=False),
        sa.Column("value", sa.LargeBinary(length=2**24 - 1), nullable=False),
        sa.Column("authorization_epoch", UUIDType(binary=True), nullable=False),
        sa.Column("is_encrypted", sa.Boolean, server_default=sa.true(), nullable=False),
        *_audit_columns(),
        sa.UniqueConstraint(
            "extension_id",
            "user_fk",
            "resource",
            "generation",
            "key",
            name="uq_extension_secret_scope",
        ),
    )
    create_index("extension_secrets", "ix_extension_secrets_resource", ["resource"])
    create_table(
        "semantic_layer_drafts",
        sa.Column("uuid", UUIDType(binary=True), primary_key=True),
        sa.Column(
            "user_fk",
            sa.Integer,
            sa.ForeignKey("ab_user.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("type", sa.String(255), nullable=False),
        sa.Column(
            "configuration", encrypted_field_factory.create(JSONType), nullable=False
        ),
        sa.Column("generation", UUIDType(binary=True), nullable=False),
        sa.Column("target_uuid", UUIDType(binary=True)),
        sa.Column("base_generation", UUIDType(binary=True)),
        sa.Column("expires_on", sa.DateTime, nullable=False),
        *_audit_columns(),
    )
    create_table(
        "semantic_oauth2_attempts",
        sa.Column("uuid", UUIDType(binary=True), primary_key=True),
        sa.Column("nonce_hash", sa.String(64), unique=True, nullable=False),
        sa.Column(
            "user_fk",
            sa.Integer,
            sa.ForeignKey("ab_user.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("payload", encrypted_field_factory.create(JSONType), nullable=False),
        sa.Column("expires_on", sa.DateTime, nullable=False),
        *_audit_columns(),
    )
    create_index(
        "semantic_layer_drafts", "ix_semantic_layer_drafts_expires_on", ["expires_on"]
    )
    create_index(
        "semantic_oauth2_attempts",
        "ix_semantic_oauth2_attempts_expires_on",
        ["expires_on"],
    )
    add_columns(
        "semantic_layers",
        sa.Column("credential_generation", UUIDType(binary=True), nullable=True),
    )
    table = sa.table(
        "semantic_layers",
        sa.column("uuid", UUIDType(binary=True)),
        sa.column("credential_generation", UUIDType(binary=True)),
    )
    connection = op.get_bind()
    for identifier in connection.execute(
        sa.select(table.c.uuid).where(table.c.credential_generation.is_(None))
    ).scalars():
        connection.execute(
            table.update()
            .where(table.c.uuid == identifier)
            .where(table.c.credential_generation.is_(None))
            .values(credential_generation=uuid4())
        )
    # Older application writers omit this column during rolling deployments.
    # The host initializes their NULL generation under the resource lock.


def downgrade() -> None:
    """Remove private OAuth data while leaving persistent storage unchanged."""
    drop_table("semantic_oauth2_attempts")
    drop_table("semantic_layer_drafts")
    drop_table("extension_secrets")
    drop_columns("semantic_layers", "credential_generation")
