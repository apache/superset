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
"""Merge extension OAuth storage with master.

Revision ID: b7f1c8d42a63
Revises: 4c8f2a1d9b73, 13b4f8cd7ce7
Create Date: 2026-12-09 00:00:00.000000
"""

revision = "b7f1c8d42a63"
down_revision = ("4c8f2a1d9b73", "13b4f8cd7ce7")


def upgrade() -> None:
    """Join both migration branches without changing the schema."""
    pass


def downgrade() -> None:
    """Restore both parent heads without changing the schema."""
    pass
