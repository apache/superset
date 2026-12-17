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

"""Owned, expiring OAuth configuration drafts and atomic credential promotion."""

from __future__ import annotations

import hashlib
from datetime import datetime, timedelta
from typing import Any, TYPE_CHECKING
from uuid import UUID, uuid4

from flask_appbuilder import Model
from sqlalchemy import (
    Column,
    DateTime,
    delete,
    ForeignKey,
    Integer,
    select,
    String,
    update,
)
from sqlalchemy.orm import Mapped, Session
from sqlalchemy_utils import UUIDType
from sqlalchemy_utils.types.json import JSONType

from superset import db, security_manager
from superset.extensions import encrypted_field_factory
from superset.extensions.storage.secret_model import ExtensionSecret
from superset.models.helpers import AuditMixinNullable
from superset.semantic_layers.resource_lock import lock_resource, reserve_sqlite_writer
from superset.utils import json
from superset.utils.core import get_user_id

if TYPE_CHECKING:
    from superset.semantic_layers.models import SemanticLayer


class SemanticLayerDraft(AuditMixinNullable, Model):
    """Private configuration, never included in saved-layer listings."""

    __tablename__ = "semantic_layer_drafts"
    uuid: Mapped[UUID] = Column(UUIDType(binary=True), primary_key=True, default=uuid4)
    user_fk: Mapped[int] = Column(
        Integer, ForeignKey("ab_user.id", ondelete="CASCADE"), nullable=False
    )
    type: Mapped[str] = Column(String(255), nullable=False)
    configuration: Mapped[str] = Column(
        encrypted_field_factory.create(JSONType), nullable=False
    )
    generation: Mapped[UUID] = Column(
        UUIDType(binary=True), nullable=False, default=uuid4
    )
    target_uuid: Mapped[UUID | None] = Column(UUIDType(binary=True), nullable=True)
    base_generation: Mapped[UUID | None] = Column(UUIDType(binary=True), nullable=True)
    expires_on: Mapped[datetime] = Column(DateTime, nullable=False, index=True)


def require_manager() -> int:
    """Refuse guests and principals without connection-management capability."""
    user_id = get_user_id()
    if (
        user_id is None
        or security_manager.is_guest_user()
        or not security_manager.can_access("can_write", "SemanticLayer")
    ):
        raise ValueError("Connection management permission is required")
    return user_id


def load_draft(
    session: Session, identifier: str, *, lock: bool = False
) -> SemanticLayerDraft:
    """Load only this manager's unexpired draft, with optional promotion lock."""
    user_id = require_manager()
    try:
        parsed_identifier = UUID(identifier)
    except (ValueError, TypeError, AttributeError):
        raise ValueError("Invalid draft identifier") from None
    if lock:
        lock_resource(
            session.connection(), SemanticLayerDraft.__table__, parsed_identifier
        )
    statement = select(SemanticLayerDraft).where(
        SemanticLayerDraft.uuid == parsed_identifier,
        SemanticLayerDraft.user_fk == user_id,
        SemanticLayerDraft.expires_on > datetime.utcnow(),
    )
    if lock:
        statement = statement.with_for_update().execution_options(
            populate_existing=True
        )
    draft = session.scalar(statement)
    if draft is None:
        raise ValueError("Configuration draft is unavailable or expired")
    if draft.target_uuid is not None:
        from superset.commands.utils import current_user_can_modify_object
        from superset.semantic_layers.models import SemanticLayer

        target = session.scalar(
            select(SemanticLayer).where(SemanticLayer.uuid == draft.target_uuid)
        )
        if target is None or not current_user_can_modify_object(target):
            raise ValueError("Connection is unavailable")
        target.raise_for_access()
    return draft


def auth_binding(sl_type: str, configuration: dict[str, Any]) -> str:
    """Fingerprint the provider's explicit OAuth and credential destinations."""
    from dataclasses import asdict

    from superset_core.semantic_layers.oauth2 import OAuth2Config

    from superset.semantic_layers.registry import registry

    provider = registry[sl_type]
    parsed = provider.configuration_class.model_validate(configuration)
    oauth = provider.get_oauth2_config(parsed)
    material = asdict(oauth) if isinstance(oauth, OAuth2Config) else configuration
    return hashlib.sha256(json.dumps(material, sort_keys=True).encode()).hexdigest()


def _draft_target(
    data: dict[str, Any], draft: SemanticLayerDraft | None
) -> SemanticLayer:
    """Read and validate the browser's baseline and configuration under one lock."""
    from superset.commands.utils import current_user_can_modify_object
    from superset.semantic_layers.models import SemanticLayer

    target_id = data["semantic_layer_uuid"]
    statement = select(SemanticLayer).where(SemanticLayer.uuid == target_id)
    target = db.session.scalar(statement)
    if target is None or not current_user_can_modify_object(target):
        raise ValueError("Connection is unavailable")
    target.raise_for_access()
    shared = target.credential_generation is not None
    lock_resource(
        db.session.connection(), SemanticLayer.__table__, target_id, shared=shared
    )
    target = db.session.scalar(
        statement.with_for_update(read=shared).execution_options(populate_existing=True)
    )
    if target is None or not current_user_can_modify_object(target):
        raise ValueError("Connection is unavailable")
    target.raise_for_access()
    if (
        "base_generation" not in data
        or data["base_generation"] != target.credential_generation
        or (draft is not None and draft.base_generation != target.credential_generation)
    ):
        raise ValueError("Connection changed while this dialog was open; reopen it")
    if target.credential_generation is None:
        from sqlalchemy.orm.attributes import set_committed_value

        lock_resource(db.session.connection(), SemanticLayer.__table__, target_id)
        generation = uuid4()
        db.session.execute(
            update(SemanticLayer)
            .where(SemanticLayer.uuid == target_id)
            .values(
                credential_generation=generation,
                changed_on=SemanticLayer.changed_on,
                changed_by_fk=SemanticLayer.changed_by_fk,
            )
            .execution_options(synchronize_session=False)
        )
        set_committed_value(target, "credential_generation", generation)
    return target


def save_draft(
    data: dict[str, Any], identifier: str | None = None
) -> SemanticLayerDraft:
    """Stage configuration without altering a saved layer or another user's grant."""
    from superset.commands.semantic_layer.update import unmask_stored_configuration
    from superset.semantic_layers.registry import registry

    user_id = require_manager()
    from marshmallow import ValidationError

    from superset.semantic_layers.schemas import SemanticLayerDraftSchema

    try:
        data = SemanticLayerDraftSchema().load(data)
    except ValidationError:
        raise ValueError("Invalid configuration draft") from None
    configuration = data["configuration"]
    target_id = data.get("semantic_layer_uuid")
    target = None
    base_generation = None
    # Take the draft lock before its target, matching promotion and cleanup.
    draft = load_draft(db.session, identifier, lock=True) if identifier else None
    if target_id:
        target = _draft_target(data, draft)
        base_generation = target.credential_generation
        configuration = unmask_stored_configuration(
            target.configuration, configuration, target.type
        )
    sl_type = target.type if target is not None else data.get("type")
    if sl_type not in registry:
        raise ValueError("Unknown semantic layer type")
    if draft is not None:
        if draft.type != sl_type or str(draft.target_uuid or "") != str(
            target_id or ""
        ):
            raise ValueError("Configuration draft target cannot change")
        before = json.loads(draft.configuration)
        try:
            unchanged = auth_binding(sl_type, before) == auth_binding(
                sl_type, configuration
            )
        except ValueError:
            unchanged = before == configuration
        if before != configuration:
            # Pending callbacks also capture the full configuration hash.
            if not unchanged:
                db.session.execute(
                    delete(ExtensionSecret).where(
                        ExtensionSecret.resource == str(draft.uuid)
                    )
                )
                draft.generation = uuid4()
        draft.configuration = json.dumps(configuration)
    else:
        draft = SemanticLayerDraft(
            uuid=uuid4(),
            user_fk=user_id,
            type=sl_type,
            configuration=json.dumps(configuration),
            generation=uuid4(),
            target_uuid=target.uuid if target else None,
            base_generation=base_generation,
            expires_on=datetime.utcnow() + timedelta(hours=24),
        )
        db.session.add(draft)
    db.session.commit()  # pylint: disable=consider-using-transaction
    return draft


def discard_draft(identifier: str) -> None:
    """Remove owned staged credentials and configuration together."""
    draft = load_draft(db.session, identifier, lock=True)
    db.session.execute(
        delete(ExtensionSecret).where(ExtensionSecret.resource == str(draft.uuid))
    )
    db.session.delete(draft)
    db.session.commit()  # pylint: disable=consider-using-transaction


def promote_draft(
    identifier: str, layer: Any, configuration: dict[str, Any], *, creating: bool
) -> None:
    """Consume a matching draft in the caller's connection-save transaction."""
    from superset.extensions.storage.secrets import (
        decode_secret,
        encode_secret,
        SecretScope,
    )

    draft = load_draft(db.session, identifier, lock=True)
    if draft.type != layer.type or json.loads(draft.configuration) != configuration:
        raise ValueError("Configuration changed; refresh the draft before saving")
    if creating:
        if draft.target_uuid is not None:
            raise ValueError("An edit draft cannot create a connection")
        layer.uuid = draft.uuid
        layer.credential_generation = draft.generation
    else:
        from superset.semantic_layers.models import SemanticLayer

        lock_resource(db.session.connection(), SemanticLayer.__table__, layer.uuid)
        current_generation = db.session.scalar(
            select(SemanticLayer.credential_generation)
            .where(SemanticLayer.uuid == layer.uuid)
            .with_for_update()
        )
        if current_generation != draft.base_generation:
            raise ValueError("Connection changed while this dialog was open; reopen it")
        if (
            draft.target_uuid != layer.uuid
            or draft.base_generation != layer.credential_generation
        ):
            raise ValueError("Connection changed while this dialog was open; reopen it")
        changed = json.loads(layer.configuration) != configuration
        generation = (
            uuid4() if changed or current_generation is None else current_generation
        )
        if changed:
            db.session.execute(
                delete(ExtensionSecret).where(
                    ExtensionSecret.resource == str(layer.uuid)
                )
            )
        entries = db.session.scalars(
            select(ExtensionSecret)
            .where(
                ExtensionSecret.resource == str(draft.uuid),
                ExtensionSecret.user_fk == draft.user_fk,
            )
            .with_for_update()
        ).all()
        for entry in entries:
            if not changed:
                db.session.execute(
                    delete(ExtensionSecret).where(
                        ExtensionSecret.extension_id == entry.extension_id,
                        ExtensionSecret.resource == str(layer.uuid),
                        ExtensionSecret.user_fk == entry.user_fk,
                        ExtensionSecret.generation == str(generation),
                        ExtensionSecret.key == entry.key,
                    )
                )
            old = SecretScope(
                entry.extension_id, entry.user_fk, entry.resource, entry.generation
            )
            value = decode_secret(entry, old, db.session)
            entry.resource = str(layer.uuid)
            entry.generation = str(generation)
            entry.value = encode_secret(
                value,
                SecretScope(
                    entry.extension_id, entry.user_fk, entry.resource, entry.generation
                ),
                db.session,
            )
        layer.credential_generation = generation
    db.session.delete(draft)


def prune_drafts(max_rows: int = 1000) -> None:
    """Delete expired private drafts and their otherwise unreachable secrets."""
    cutoff = datetime.utcnow()
    reserve_sqlite_writer(db.session.connection(), SemanticLayerDraft.__table__)
    expired = (
        select(SemanticLayerDraft.uuid)
        .where(SemanticLayerDraft.expires_on <= cutoff)
        .order_by(SemanticLayerDraft.expires_on, SemanticLayerDraft.uuid)
        .limit(max_rows)
        .with_for_update()
    )
    candidates = list(db.session.scalars(expired))
    identifiers = [str(value) for value in candidates]
    if identifiers:
        db.session.execute(
            delete(ExtensionSecret).where(ExtensionSecret.resource.in_(identifiers))
        )
        db.session.execute(
            delete(SemanticLayerDraft).where(SemanticLayerDraft.uuid.in_(candidates))
        )
