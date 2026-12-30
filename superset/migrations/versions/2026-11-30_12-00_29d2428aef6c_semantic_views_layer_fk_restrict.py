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
"""Make the semantic view to semantic layer foreign key restrictive.

Deleting a semantic layer used to delete its semantic views through
``ON DELETE CASCADE``. A layer delete is now refused while views remain, the way
a database delete is refused while datasets remain, so the database itself must
also refuse: a view created while a layer delete is in flight then fails the
delete instead of being removed with it.

``redefine`` drops the existing constraint, whatever its reflected name, and
creates ``fk_semantic_views_semantic_layer_uuid_semantic_layers``. On SQLite the
batch rebuild names the original unnamed constraint through the same naming
convention, so the rebuilt table keeps exactly one layer foreign key.
Downgrade restores ``ON DELETE CASCADE`` under the same new name rather than
the original dialect-generated one; later migrations find it by reflection.

Revision ID: 29d2428aef6c
Revises: d8b11b8e1abb
Create Date: 2026-11-30 12:00:00.000000

"""

from superset.migrations.shared.constraints import ForeignKey, redefine

revision = "29d2428aef6c"
down_revision = "d8b11b8e1abb"

layer_foreign_key: ForeignKey = ForeignKey(
    table="semantic_views",
    referent_table="semantic_layers",
    local_cols=["semantic_layer_uuid"],
    remote_cols=["uuid"],
)


def upgrade() -> None:
    """Remove ON DELETE CASCADE from the layer foreign key."""
    redefine(layer_foreign_key)


def downgrade() -> None:
    """Restore ON DELETE CASCADE on the layer foreign key."""
    redefine(layer_foreign_key, on_delete="CASCADE")
