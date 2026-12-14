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
"""add frontend_access to extension_storage

Adds a non-null ``frontend_access`` column to ``extension_storage``. It holds
how much of a shared row the extension storage REST routes serve (``none``,
``read`` or ``readwrite``), capped by the extension's manifest. The server
default is ``none``, so rows written before this revision are served to the
extension's backend only.

Revision ID: 1f5e57f7e953
Revises: 5a779852c303
Create Date: 2026-12-14 12:00:00.000000

"""

import sqlalchemy as sa

from superset.migrations.shared.utils import add_columns, drop_columns

# revision identifiers, used by Alembic.
revision = "1f5e57f7e953"
down_revision = "5a779852c303"


def upgrade() -> None:
    """Add ``frontend_access`` to ``extension_storage``, defaulting to none."""
    add_columns(
        "extension_storage",
        sa.Column(
            "frontend_access",
            sa.String(16),
            nullable=False,
            server_default="none",
        ),
    )


def downgrade() -> None:
    """Drop ``frontend_access`` from ``extension_storage``."""
    drop_columns("extension_storage", "frontend_access")
