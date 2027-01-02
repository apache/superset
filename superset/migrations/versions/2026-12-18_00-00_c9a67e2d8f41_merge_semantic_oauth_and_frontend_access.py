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
"""Merge semantic OAuth and extension frontend access.

Revision ID: c9a67e2d8f41
Revises: b7f1c8d42a63, 1f5e57f7e953
Create Date: 2026-12-18 00:00:00.000000
"""

revision = "c9a67e2d8f41"
down_revision = ("b7f1c8d42a63", "1f5e57f7e953")


def upgrade() -> None:
    """Join both migration branches without changing the schema."""
    pass


def downgrade() -> None:
    """Restore both parent heads without changing the schema."""
    pass
