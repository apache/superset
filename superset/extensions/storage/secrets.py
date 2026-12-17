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

"""Host-only extension secrets with fresh, independently committed sessions."""

from __future__ import annotations

import hashlib
import hmac
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Iterator
from uuid import UUID, uuid4

from flask import current_app
from sqlalchemy import select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import StaleDataError
from superset_core.extensions.storage.secrets import SecretsState as CoreSecretsState

from superset import db
from superset.extensions.storage.connection import credential_bind
from superset.extensions.storage.persistent_dao import (
    EncryptedBytesType,
    MAX_KEY_LENGTH,
)
from superset.extensions.storage.secret_model import ExtensionSecret
from superset.extensions.storage.utils import (
    get_current_extension_id,
    get_current_user_id,
)
from superset.utils import json
from superset.utils.encrypt import (
    DEFAULT_ENCRYPTION_ENGINE_NAME,
    resolve_encryption_engine,
)

# None means an ordinary extension call; an empty string is an unbound semantic call.
semantic_secret_resource: ContextVar[str | None] = ContextVar(
    "semantic_secret_resource", default=None
)


@dataclass(frozen=True)
class SecretScope:
    """An identity established by host context, never by browser storage input."""

    extension_id: str
    user_fk: int
    resource: str
    generation: str


def secret_key(master: str, scope: SecretScope) -> str:
    """Separate secret encryption from persistent storage and other resources."""
    return hmac.new(
        master.encode(),
        json.dumps(
            [
                "extension-secrets-v1",
                scope.extension_id,
                scope.user_fk,
                scope.resource,
                scope.generation,
            ],
            separators=(",", ":"),
        ).encode(),
        hashlib.sha256,
    ).hexdigest()


def encryption_type(
    scope: SecretScope, master: str | None = None
) -> EncryptedBytesType:
    """Build the configured cipher with the same derivation used by rotation."""
    return EncryptedBytesType(
        key=secret_key(master or current_app.config["SECRET_KEY"], scope),
        engine=resolve_encryption_engine(
            current_app.config.get(
                "SQLALCHEMY_ENCRYPTED_FIELD_ENGINE", DEFAULT_ENCRYPTION_ENGINE_NAME
            )
        ),
    )


def _scope(session: Session, *, lock: bool = False) -> SecretScope:
    """Resolve the active resource afresh, rejecting deleted or unbound layers."""
    extension_id = get_current_extension_id("secrets_state")
    user_id = get_current_user_id("secrets_state")
    resource = semantic_secret_resource.get()
    if resource is None:
        return SecretScope(extension_id, user_id, "extension", "extension")
    if not resource:
        raise ValueError("Save or create a private draft before accessing credentials")
    resource = str(UUID(resource))
    from superset.semantic_layers.drafts import load_draft
    from superset.semantic_layers.models import SemanticLayer
    from superset.semantic_layers.resource_lock import (
        lock_resource,
        reserve_sqlite_writer,
    )

    statement = select(SemanticLayer).where(SemanticLayer.uuid == UUID(resource))
    layer = session.scalar(statement)
    if layer is not None and lock:
        # Drafts have no saved-layer row. Avoid locking that missing primary
        # key: InnoDB gap locks could block unrelated connection creation.
        lock_resource(
            session.connection(), SemanticLayer.__table__, UUID(resource), shared=True
        )
        layer = session.scalar(
            statement.with_for_update(read=True).execution_options(
                populate_existing=True
            )
        )
    if layer is not None:
        from superset.semantic_layers.registry import _extension_manifests

        manifest = _extension_manifests.get(layer.type)
        if manifest is None or manifest.id != extension_id:
            raise ValueError("Credential resource does not belong to this extension")
        if layer.credential_generation is None:
            if not lock:
                # No credential can belong to a resource without a generation.
                # Reads must not initialize it or change its audit history.
                return SecretScope(extension_id, user_id, resource, "")
            # Release shared locks before acquiring an exclusive initialization
            # lock. These sessions contain only independent credential work.
            session.rollback()  # pylint: disable=consider-using-transaction
            lock_resource(session.connection(), SemanticLayer.__table__, UUID(resource))
            session.execute(
                update(SemanticLayer)
                .where(
                    SemanticLayer.uuid == UUID(resource),
                    SemanticLayer.credential_generation.is_(None),
                )
                .values(
                    credential_generation=uuid4(),
                    changed_on=SemanticLayer.changed_on,
                    changed_by_fk=SemanticLayer.changed_by_fk,
                )
            )
            session.commit()  # pylint: disable=consider-using-transaction
            if lock:
                # Initialization ended BEGIN IMMEDIATE. Re-reserve the writer
                # before the recursive lookup can establish a read snapshot.
                reserve_sqlite_writer(session.connection(), SemanticLayer.__table__)
            return _scope(session, lock=lock)
        return SecretScope(
            extension_id, user_id, resource, str(layer.credential_generation)
        )
    draft = load_draft(session, resource, lock=lock)
    from superset.semantic_layers.registry import _extension_manifests

    manifest = _extension_manifests.get(draft.type)
    if manifest is None or manifest.id != extension_id:
        raise ValueError("Credential draft does not belong to this extension")
    return SecretScope(extension_id, user_id, resource, str(draft.generation))


def decode_secret(entry: ExtensionSecret, scope: SecretScope, session: Session) -> Any:
    """Decrypt one JSON value without retaining an ORM identity between calls."""
    raw = encryption_type(scope).process_result_value(
        entry.value, session.get_bind().dialect
    )
    if raw is None:
        raise ValueError("Missing encrypted secret")
    return json.loads(raw)


def encode_secret(value: Any, scope: SecretScope, session: Session) -> bytes:
    """Encrypt JSON before storing it; no codec or plaintext mode is exposed."""
    encoded = json.dumps(value).encode()
    maximum = current_app.config.get("EXTENSIONS_SECRETS_STORAGE", {}).get(
        "MAX_VALUE_SIZE", 65536
    )
    if len(encoded) > maximum:
        raise ValueError("Secret exceeds the configured size limit")
    return encryption_type(scope).process_bind_param(
        encoded, session.get_bind().dialect
    )


@contextmanager
def locked_secret(key: str) -> Iterator[tuple[Session, ExtensionSecret, SecretScope]]:
    """Serialize one secret, including network refresh, outside caller work.

    Database row locks have transaction lifetime, so slow exchanges cannot outlive
    a lease. SQLite uses its writer reservation because it has no row locks.
    """
    if not key or len(key) > MAX_KEY_LENGTH:
        raise ValueError("Invalid secret key")
    engine = credential_bind(db.session, ExtensionSecret)
    for attempt in range(3):
        session = Session(bind=engine)
        try:
            if engine.dialect.name == "sqlite":
                session.execute(text("BEGIN IMMEDIATE"))
            scope = _scope(session, lock=True)
            entry = session.scalar(
                select(ExtensionSecret).filter_by(
                    extension_id=scope.extension_id,
                    user_fk=scope.user_fk,
                    resource=scope.resource,
                    generation=scope.generation,
                    key=key,
                )
            )
            if entry is None:
                entry = ExtensionSecret(
                    extension_id=scope.extension_id,
                    user_fk=scope.user_fk,
                    resource=scope.resource,
                    generation=scope.generation,
                    key=key,
                    value=encode_secret(None, scope, session),
                )
                session.add(entry)
                session.flush()
            else:
                # Lock only an existing primary key. A locking lookup of a
                # missing scoped key takes an InnoDB gap lock and can block
                # unrelated users' first inserts into the same index range.
                entry = session.scalar(
                    select(ExtensionSecret)
                    .where(ExtensionSecret.uuid == entry.uuid)
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
                if entry is None or (
                    entry.extension_id,
                    entry.user_fk,
                    entry.resource,
                    entry.generation,
                    entry.key,
                ) != (
                    scope.extension_id,
                    scope.user_fk,
                    scope.resource,
                    scope.generation,
                    key,
                ):
                    raise StaleDataError("Credential changed during lookup")
        except (IntegrityError, StaleDataError):
            # This retry owns a fresh session, independent of the request transaction.
            session.rollback()  # pylint: disable=consider-using-transaction
            session.close()
            if attempt == 2:
                raise
            continue
        except BaseException:
            session.close()
            raise
        try:
            yield session, entry, scope
            session.commit()  # pylint: disable=consider-using-transaction
        except BaseException:
            # Roll back only this isolated credential transaction.
            session.rollback()  # pylint: disable=consider-using-transaction
            raise
        finally:
            session.close()
        return


class SecretsState(CoreSecretsState):
    """Fresh encrypted reads and writes in the current host-established scope."""

    @staticmethod
    def get(key: str) -> Any:
        """Read the latest committed secret using a fresh identity map."""
        with Session(bind=credential_bind(db.session, ExtensionSecret)) as session:
            scope = _scope(session)
            entry = session.scalar(
                select(ExtensionSecret).filter_by(
                    extension_id=scope.extension_id,
                    user_fk=scope.user_fk,
                    resource=scope.resource,
                    generation=scope.generation,
                    key=key,
                )
            )
            return decode_secret(entry, scope, session) if entry is not None else None

    @staticmethod
    def set(key: str, value: Any) -> None:
        """Commit independently without touching the caller's transaction."""
        with locked_secret(key) as (session, entry, scope):
            entry.value = encode_secret(value, scope, session)

    @staticmethod
    def remove(key: str) -> None:
        """Delete only this user's scoped secret in an independent transaction."""
        with locked_secret(key) as (session, entry, _scope_value):
            session.delete(entry)
