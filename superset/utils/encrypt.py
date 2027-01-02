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
import base64
import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, Optional

from flask import current_app, Flask
from flask_babel import lazy_gettext as _
from sqlalchemy import String, Table, text, TypeDecorator
from sqlalchemy.engine import Connection, Dialect, Row
from sqlalchemy_utils import EncryptedType as SqlaEncryptedType
from sqlalchemy_utils.types.encrypted.encrypted_type import (
    AesEngine,
    AesGcmEngine,
    EncryptionDecryptionBaseEngine,
)
from sqlalchemy_utils.types.encrypted.padding import (
    InvalidPaddingError,
    PADDING_MECHANISM,
)


class EncryptedType(SqlaEncryptedType):
    cache_ok = True


class BackwardCompatibleAesEngine(AesEngine):
    """AES-CBC engine that pads new writes with PKCS5, not sqlalchemy_utils'
    default "naive" scheme, while still reading values already stored under
    naive padding without a data migration.

    ``NaivePadding`` pads short plaintext with literal ``*`` bytes and unpads
    by unconditionally stripping every trailing ``*`` -- so a secret whose
    real value ends in ``*`` loses that character the next time it's
    decrypted (apache/superset#32664). PKCS5 encodes the padding length in
    the padding bytes themselves and validates it on unpad, so it can't
    silently eat real data, and it's the standard scheme
    ``sqlalchemy_utils`` ships specifically as the safe alternative to naive
    padding.

    ``decrypt`` tries PKCS5 first: ``PKCS5Padding.unpad`` is self-validating
    and raises ``InvalidPaddingError`` for anything that isn't validly
    PKCS5-padded, so it only succeeds on values this engine (or another
    PKCS5-padded source) actually wrote. Naive-padded legacy values fail
    that validation in practice, so decrypt falls back to naive unpadding
    for them -- every already-stored secret keeps decrypting correctly, no
    re-encryption pass required, while every new write is safe going
    forward.
    """

    def _set_padding_mechanism(self, padding_mechanism: str | None = None) -> None:
        super()._set_padding_mechanism("pkcs5")
        self._naive_padding_engine = PADDING_MECHANISM["naive"](self.BLOCK_SIZE)

    def decrypt(self, value: Any) -> str:
        if isinstance(value, str):
            value = str(value)
        decryptor = self.cipher.decryptor()
        raw: bytes = base64.b64decode(value)
        raw = decryptor.update(raw) + decryptor.finalize()
        try:
            unpadded: Any = self.padding_engine.unpad(raw)
        except InvalidPaddingError:
            unpadded = self._naive_padding_engine.unpad(raw)
        if isinstance(unpadded, str):
            return unpadded
        try:
            return unpadded.decode("utf-8")
        except UnicodeDecodeError:
            raise ValueError("Invalid decryption key") from None


# Named encryption engines selectable via the ``SQLALCHEMY_ENCRYPTED_FIELD_ENGINE``
# config. "aes" (AES-CBC) is the historical default; "aes-gcm" is authenticated
# encryption (recommended for new deployments). NOTE: switching an existing
# deployment from "aes" to "aes-gcm" requires re-encrypting all stored secrets
# first — see the SIP referenced in the docs. Changing this on a populated
# database without that migration will make existing secrets undecryptable.
# "aes" resolves to BackwardCompatibleAesEngine, not the raw sqlalchemy_utils
# AesEngine: it's a drop-in subclass, so this needs no migration of its own
# (see that class's docstring) — new writes use safe PKCS5 padding, and
# already-stored naive-padded values keep reading back correctly.
ENCRYPTION_ENGINES: dict[str, type[EncryptionDecryptionBaseEngine]] = {
    "aes": BackwardCompatibleAesEngine,
    "aes-gcm": AesGcmEngine,
}

# The historical fallback engine when the config does not name one.
DEFAULT_ENCRYPTION_ENGINE_NAME = "aes"

# Tables that store encrypted data in a plain column gated by a boolean flag
# rather than using EncryptedType directly.  Each entry is a 3-tuple of
# (table_name, value_column, is_encrypted_flag_column).  SecretsMigrator.run()
# handles these via a second pass that SELECTs only flagged rows and re-encrypts
# them with the same logic used for declared EncryptedType columns.
CONDITIONAL_ENCRYPTED_TABLES: list[tuple[str, str, str]] = [
    ("extension_storage", "value", "is_encrypted"),
]

# Engines whose ciphertext is authenticated: a successful decrypt is
# cryptographic proof the value is genuinely in that form. AES-GCM carries an
# authentication tag; AES-CBC does not, so a CBC "success" can be coincidental.
# Classification logic (the migrator's idempotency fast path) must let an
# authenticated decrypt win over an unauthenticated one, never the reverse.
AUTHENTICATED_ENGINES: frozenset[type[EncryptionDecryptionBaseEngine]] = frozenset(
    {AesGcmEngine}
)


def _is_authenticated_engine(engine: type[EncryptionDecryptionBaseEngine]) -> bool:
    """Return whether ``engine`` produces authenticated ciphertext (e.g. AES-GCM)."""
    return engine in AUTHENTICATED_ENGINES


def _auth_probe_keys(
    target_key: str | None, previous_key: str | None
) -> set[str] | None:
    """Keys for the authenticated-engine probe, or None for the defaults.

    Per-row key overrides (see ``_row_keys``) must be probed instead of the
    migrator's own keys; None keeps the migrator's defaults.
    """
    if target_key is None and previous_key is None:
        return None
    return {key for key in (target_key, previous_key) if key is not None}


def resolve_encryption_engine(
    engine_name: Any,
) -> type[EncryptionDecryptionBaseEngine]:
    """Resolve a configured engine name to its engine class, fail-closed.

    The value is normalized (trimmed, lower-cased, underscores → hyphens) so it
    matches the case-insensitive CLI ``click.Choice``. An unrecognized name
    raises so a misconfiguration fails at field-construction (startup) rather
    than silently degrading to unauthenticated AES-CBC — which would let an
    operator who typo'd ``"aes_gcm"`` believe they had authenticated encryption,
    and, after a GCM migration, write new secrets as CBC into a GCM database.

    The offending value is deliberately kept out of the error message: it comes
    from the app config (which also holds ``SECRET_KEY``), and static analysis
    flags interpolating config-sourced values into logs/errors as potential
    clear-text secret exposure. The set of valid engine names is enough to
    diagnose a typo.
    """
    # A non-string config value (e.g. ``None`` from a custom override) must take
    # the same fail-closed path rather than blowing up with an ``AttributeError``
    # during field construction.
    if not isinstance(engine_name, str):
        raise ValueError(
            "Unrecognized SQLALCHEMY_ENCRYPTED_FIELD_ENGINE. Valid engines: "
            + ", ".join(sorted(ENCRYPTION_ENGINES))
        )
    normalized = engine_name.strip().lower().replace("_", "-")
    try:
        return ENCRYPTION_ENGINES[normalized]
    except KeyError:
        raise ValueError(
            "Unrecognized SQLALCHEMY_ENCRYPTED_FIELD_ENGINE. Valid engines: "
            + ", ".join(sorted(ENCRYPTION_ENGINES))
        ) from None


ENC_ADAPTER_TAG_ATTR_NAME = "__created_by_enc_field_adapter__"
logger = logging.getLogger(__name__)


@dataclass
class ReEncryptStats:
    """Per-value outcome counts for a SecretsMigrator.run() invocation."""

    re_encrypted: int = 0
    skipped: int = 0
    null: int = 0
    failed: int = 0


class AbstractEncryptedFieldAdapter(ABC):  # pylint: disable=too-few-public-methods
    @abstractmethod
    def create(
        self,
        app_config: Optional[dict[str, Any]],
        *args: list[Any],
        **kwargs: Optional[dict[str, Any]],
    ) -> TypeDecorator:
        pass


class SQLAlchemyUtilsAdapter(  # pylint: disable=too-few-public-methods
    AbstractEncryptedFieldAdapter
):
    def create(
        self,
        app_config: Optional[dict[str, Any]],
        *args: list[Any],
        **kwargs: Optional[dict[str, Any]],
    ) -> TypeDecorator:
        if app_config:
            # Select the encryption engine from config, defaulting to the
            # historical AES-CBC engine for backward compatibility when the key
            # is absent. A *present but unrecognized* value fails closed (see
            # ``resolve_encryption_engine``) rather than silently degrading to
            # AES-CBC. An explicit ``engine`` kwarg (e.g. from the migrator)
            # always takes precedence.
            if "engine" not in kwargs:
                # Only an *absent* key defaults to AES-CBC; a present value
                # (even an empty string) is routed through the fail-closed
                # resolver so a blanked-out config does not silently degrade to
                # unauthenticated encryption.
                engine_name = app_config.get(
                    "SQLALCHEMY_ENCRYPTED_FIELD_ENGINE",
                    DEFAULT_ENCRYPTION_ENGINE_NAME,
                )
                # ``**kwargs`` is loosely annotated as ``Optional[dict]`` here, so
                # route the resolved engine class through an ``Any`` local.
                engine_cls: Any = resolve_encryption_engine(engine_name)
                kwargs["engine"] = engine_cls
            return EncryptedType(*args, lambda: app_config["SECRET_KEY"], **kwargs)

        raise Exception(  # pylint: disable=broad-exception-raised
            "Missing app_config kwarg"
        )


class EncryptedFieldFactory:
    def __init__(self) -> None:
        self._concrete_type_adapter: Optional[AbstractEncryptedFieldAdapter] = None
        self._config: Optional[dict[str, Any]] = None

    def init_app(self, app: Flask) -> None:
        self._config = app.config
        self._concrete_type_adapter = app.config[
            "SQLALCHEMY_ENCRYPTED_FIELD_TYPE_ADAPTER"
        ]()

    def create(
        self, *args: list[Any], **kwargs: Optional[dict[str, Any]]
    ) -> TypeDecorator:
        if self._concrete_type_adapter:
            adapter = self._concrete_type_adapter.create(self._config, *args, **kwargs)
            setattr(adapter, ENC_ADAPTER_TAG_ATTR_NAME, True)
            return adapter

        raise Exception(  # pylint: disable=broad-exception-raised
            "App not initialized yet. Please call init_app first"
        )

    @staticmethod
    def created_by_enc_field_factory(field: TypeDecorator) -> bool:
        return getattr(field, ENC_ADAPTER_TAG_ATTR_NAME, False)


class SecretsMigrator:
    """Re-encrypts every app-encrypted column in the ORM.

    Two modes, which can also be combined:

    - **Key rotation** — pass ``previous_secret_key``. Values are decrypted
      under the previous key and re-encrypted under the current ``SECRET_KEY``
      using the currently-configured engine.
    - **Engine migration** — pass ``target_engine`` (e.g. ``AesGcmEngine``).
      Values are decrypted under the current ``SECRET_KEY`` with the source
      engine and re-encrypted with the target engine. This is how an existing
      install moves from AES-CBC to authenticated AES-GCM without bricking
      stored secrets; the ``SECRET_KEY`` itself is unchanged.

    Both modes share the same all-or-nothing transaction and per-column
    idempotency: a value already readable in the target form is left untouched,
    so a run can be safely repeated or resumed.
    """

    def __init__(
        self,
        previous_secret_key: Optional[str] = None,
        target_engine: Optional[type[Any]] = None,
    ) -> None:
        """Configure a migration run.

        ``previous_secret_key`` enables key rotation (decrypt under the old key,
        re-encrypt under the current ``SECRET_KEY``). ``target_engine`` enables
        engine migration (e.g. ``AesGcmEngine``); in that mode the ``SECRET_KEY``
        is unchanged, so an absent ``previous_secret_key`` defaults to the current
        one. Passing both combines key rotation and engine migration in one run.
        """
        from superset import db  # pylint: disable=import-outside-toplevel

        self._db = db
        self._secret_key = current_app.config["SECRET_KEY"]
        self._target_engine = target_engine
        # In engine-migration mode the SECRET_KEY does not change: the source
        # ciphertext is decrypted under the current key (with the source
        # engine), so default the "previous" key to the current one when the
        # caller only asked for an engine change.
        if target_engine is not None and not previous_secret_key:
            previous_secret_key = self._secret_key
        self._previous_secret_key = previous_secret_key
        self._dialect: Dialect = db.engine.url.get_dialect()

    def discover_encrypted_fields(
        self,
    ) -> dict[str, tuple[Table, dict[str, EncryptedType]]]:
        """
        Iterates over ORM-mapped tables, looking for EncryptedType columns
        along the way. Builds up a dict of
        table_name -> (Table, dict of col_name: enc type instance)

        Superset's ORM models inherit from Flask-AppBuilder's declarative base
        (`flask_appbuilder.Model`), whose MetaData is distinct from
        `db.metadata`. We combine both sources so encrypted columns are found
        regardless of which base a model uses. FAB's metadata takes precedence
        when a table name appears in both registries.

        The Table object is returned alongside the encrypted columns so callers
        can introspect the schema (notably the primary key) without assuming a
        conventional `id` column — some tables (e.g. `semantic_layers`) use a
        `uuid` primary key instead.

        :return: mapping of table name to (Table, {column name: EncryptedType})
        """
        from flask_appbuilder import (  # pylint: disable=import-outside-toplevel
            Model as FABModel,
        )

        meta_info: dict[str, tuple[Table, dict[str, EncryptedType]]] = {}

        tables: dict[str, Any] = dict(FABModel.metadata.tables)
        for table_name, table in self._db.metadata.tables.items():
            tables.setdefault(table_name, table)

        for table_name, table in tables.items():
            for col_name, col in table.columns.items():
                if isinstance(col.type, EncryptedType):
                    _, cols = meta_info.get(table_name, (table, {}))
                    cols[col_name] = col.type
                    meta_info[table_name] = (table, cols)

        return meta_info

    @staticmethod
    def _read_bytes(col_name: str, value: Any) -> Optional[bytes]:
        if value is None or isinstance(value, bytes):
            return value
        # Note that the Postgres Driver returns memoryview's for BLOB types
        if isinstance(value, memoryview):
            return value.tobytes()
        if isinstance(value, str):
            return bytes(value.encode("utf8"))

        # Just bail if we haven't seen this type before...
        raise ValueError(
            _(
                "DB column %(col_name)s has unknown type: %(value_type)s",
                col_name=col_name,
                value_type=type(value),
            )
        )

    @staticmethod
    def _select_columns_from_table(
        conn: Connection,
        pk_columns: list[str],
        column_names: list[str],
        table_name: str,
    ) -> Row:
        cols = ",".join(pk_columns + column_names)
        return conn.execute(text(f"SELECT {cols} FROM {table_name}"))  # noqa: S608

    def _target_type(
        self, encrypted_type: EncryptedType, key: str | None = None
    ) -> EncryptedType:
        """The EncryptedType to re-encrypt a value *into*.

        For a key rotation this is the column's own configured type (current
        engine + lazily-resolved current key). For an engine migration it is a
        type pinned to the requested target engine under the current key.

        ``key`` overrides the key for values encrypted under a per-row key
        (see ``_row_keys``); when omitted the migrator's current key is used.
        """
        if self._target_engine is None:
            return encrypted_type
        return EncryptedType(
            type_in=encrypted_type.underlying_type,
            key=key if key is not None else self._secret_key,
            engine=self._target_engine,
        )

    def _source_decryptors(
        self,
        encrypted_type: EncryptedType,
        target_key: str | None = None,
        previous_key: str | None = None,
    ) -> list[EncryptedType]:
        """Candidate decryptors, tried in order, to recover a value's plaintext.

        1. The column's configured type — current key + currently-configured
           engine. During an engine migration this reads the source ciphertext
           while the config still points at the source engine.
        2. The previous key under each supported engine. Trying the column's
           configured engine covers ``SECRET_KEY`` rotation for any engine
           (including AES-GCM); also trying the historical AES-CBC engine
           covers an engine migration whose config was flipped to the target
           engine *before* the migrator ran (the source data is still CBC under
           the current key, which the previous key defaults to in
           engine-migration mode).

        ``target_key``/``previous_key`` override the keys for values encrypted
        under per-row keys (see ``_row_keys``); when omitted the migrator's
        own current/previous keys are used.
        """
        decryptors = [encrypted_type]
        effective_previous = (
            previous_key if previous_key is not None else self._previous_secret_key
        )
        if effective_previous:
            effective_target = (
                target_key if target_key is not None else self._secret_key
            )
            # Try the column's own engine first, then any remaining supported
            # engines (notably the historical AES-CBC), de-duplicated so we
            # never build the same decryptor twice.
            engines: list[type[EncryptionDecryptionBaseEngine]] = [
                type(encrypted_type.engine)
            ]
            for engine in ENCRYPTION_ENGINES.values():
                if engine not in engines:
                    engines.append(engine)
            # When the previous key equals the current key (engine-migration
            # mode, or a no-op rotation) the column's own engine under that key
            # is already ``decryptors[0]``; don't append it again as a fallback.
            if effective_previous == effective_target:
                engines = engines[1:]
            decryptors.extend(
                EncryptedType(
                    type_in=encrypted_type.underlying_type,
                    key=effective_previous,
                    engine=engine,
                )
                for engine in engines
            )
        return decryptors

    def _decrypts_under_authenticated_engine(
        self,
        encrypted_type: EncryptedType,
        raw_value: bytes,
        keys: set[str] | None = None,
    ) -> bool:
        """Whether ``raw_value`` decrypts under any authenticated engine.

        A successful authenticated (AES-GCM) decrypt is cryptographic proof the
        value is genuinely in that engine's form — the authentication tag makes
        a coincidental success negligibly unlikely. Tried under both the current
        and previous keys so it holds during a combined key-rotation + engine
        migration. Used to stop an *unauthenticated* target decrypt from
        coincidentally classifying an authenticated value as "already migrated".

        ``keys`` overrides the keys to try (for values encrypted under
        per-row keys, see ``_row_keys``); when omitted the migrator's own
        current and previous keys are used.
        """
        if keys is None:
            keys = {self._secret_key}
            if self._previous_secret_key:
                keys.add(self._previous_secret_key)
        for engine in AUTHENTICATED_ENGINES:
            for key in keys:
                try:
                    EncryptedType(
                        type_in=encrypted_type.underlying_type,
                        key=key,
                        engine=engine,
                    ).process_result_value(raw_value, self._dialect)
                except Exception:  # noqa: BLE001, S112  # pylint: disable=broad-except
                    continue
                return True
        return False

    def _row_keys(self, user_fk: int | None) -> tuple[str | None, str | None]:
        """(target_key, previous_key) overrides for one conditional-table row.

        User-scoped extension storage rows are encrypted under a key derived
        from the master secret and the user id (see ``_derive_key`` in
        ``superset.extensions.storage.persistent_dao``); shared rows
        (``user_fk`` NULL) use the master secret directly and need no
        overrides, so ``(None, None)`` preserves the migrator's default key
        handling for them.
        """
        if user_fk is None:
            return None, None
        # Local import: persistent_dao imports this module, so a top-level
        # import would be circular.
        from superset.extensions.storage.persistent_dao import (  # pylint: disable=import-outside-toplevel
            _derive_key,
        )

        target_key = _derive_key(self._secret_key, user_fk)
        previous_key = (
            _derive_key(self._previous_secret_key, user_fk)
            if self._previous_secret_key is not None
            else None
        )
        return target_key, previous_key

    def _re_encrypt_row(
        self,
        conn: Connection,
        row: Row,
        table_name: str,
        columns: dict[str, EncryptedType],
        pk_columns: list[str],
        stats: ReEncryptStats,
        target_key: str | None = None,
        previous_key: str | None = None,
    ) -> None:
        """
        Re-encrypts all columns in a Row into the target form.

        The "target form" is current-key + currently-configured engine for a
        ``SECRET_KEY`` rotation, or current-key + the requested engine for an
        engine migration (see ``_target_type``).

        ``target_key``/``previous_key`` override the keys for values encrypted
        under per-row keys (see ``_row_keys``); when omitted the migrator's own
        current/previous keys are used.

        Re-encryption is idempotent per column: a value that can already be
        read in the target form is left untouched. This keeps ``run()``
        idempotent regardless of what ``previous_secret_key`` the caller
        supplies, and lets an interrupted engine migration be resumed.
        Otherwise the plaintext is recovered from the first candidate source
        decryptor that can read it (see ``_source_decryptors``) and re-encrypted
        into the target form.

        NULL values are never encrypted, so they are reported separately
        (neither re-encrypted nor "skipped because already current").

        Per-column outcomes are accumulated onto ``stats`` so the caller can
        report a summary. Columns whose ciphertext is unreadable under any
        candidate key/engine are counted as failures and logged; the exception
        is not propagated, so processing continues. The caller is responsible
        for raising once all rows have been scanned.

        If no columns need re-encryption, no UPDATE is issued.

        :param row: Current row to reencrypt
        :param columns: Meta info from columns
        :param pk_columns: Primary key column names used to target the row
        :param stats: Mutable counters updated per column
        """
        re_encrypted_columns = {}

        for column_name, encrypted_type in columns.items():
            raw_value = self._read_bytes(column_name, row._mapping[column_name])

            # NULL values aren't encrypted; there is nothing to migrate.
            if raw_value is None:
                stats.null += 1
                continue

            target_type = self._target_type(encrypted_type, key=target_key)

            # Fast path: if the value can already be read in the target form,
            # leave it untouched. A failure here simply means we need to try the
            # source decryptors below — not a condition worth logging.
            #
            # Caveat for an *unauthenticated* target (AES-CBC, e.g. an
            # ``--engine aes`` rollback): CBC decryption has no authentication
            # tag, so an authenticated (AES-GCM) ciphertext can coincidentally
            # "decrypt" under CBC and be wrongly classified as already migrated —
            # leaving it as GCM, which then bricks once the config is flipped to
            # CBC, with the run still reporting success. So when the target is
            # unauthenticated, first rule out that the value is provably in an
            # authenticated form; an authenticated decrypt must win over an
            # unauthenticated one. (A forward migration to AES-GCM is unaffected:
            # an authenticated target read is itself proof.)
            target_is_authenticated = _is_authenticated_engine(type(target_type.engine))
            # Per-row key overrides for the authenticated-engine probe; None
            # keeps the migrator's own keys (see _decrypts_under_authenticated_engine).
            provably_authenticated = (
                not target_is_authenticated
                and self._decrypts_under_authenticated_engine(
                    encrypted_type,
                    raw_value,
                    keys=_auth_probe_keys(target_key, previous_key),
                )
            )
            if not provably_authenticated:
                try:
                    target_type.process_result_value(raw_value, self._dialect)
                except (  # noqa: S110  # pylint: disable=broad-except
                    Exception  # noqa: BLE001
                ):
                    pass
                else:
                    stats.skipped += 1
                    continue

            # Recover the plaintext from the first source decryptor that can
            # read the value (current engine/key, then previous key).
            unencrypted_value = None
            decrypted = False
            last_error: Optional[Exception] = None
            for decryptor in self._source_decryptors(
                encrypted_type, target_key=target_key, previous_key=previous_key
            ):
                try:
                    unencrypted_value = decryptor.process_result_value(
                        raw_value, self._dialect
                    )
                except Exception as ex:  # noqa: BLE001  # pylint: disable=broad-except
                    last_error = ex
                    continue
                decrypted = True
                break

            if not decrypted:
                logger.error(
                    "Column [%s.%s] cannot be decrypted under any known"
                    " key/engine (%s: %s)",
                    table_name,
                    column_name,
                    type(last_error).__name__ if last_error else "None",
                    last_error,
                )
                stats.failed += 1
                continue

            re_encrypted_columns[column_name] = target_type.process_bind_param(
                unencrypted_value,
                self._dialect,
            )
            stats.re_encrypted += 1

        if not re_encrypted_columns:
            return

        set_cols = ",".join(f"{name} = :{name}" for name in re_encrypted_columns)
        where_clause = " AND ".join(f"{pk} = :_pk_{pk}" for pk in pk_columns)
        pk_bind = {f"_pk_{pk}": row._mapping[pk] for pk in pk_columns}
        conn.execute(
            text(
                f"UPDATE {table_name} SET {set_cols} WHERE {where_clause}"  # noqa: S608
            ),
            {**pk_bind, **re_encrypted_columns},
        )

    def _re_encrypt_conditional_table(
        self,
        conn: Connection,
        table_name: str,
        value_col: str,
        flag_col: str,
        stats: ReEncryptStats,
    ) -> None:
        """Re-encrypt rows in a conditionally-encrypted table.

        Unlike declared EncryptedType columns, these tables store encrypted and
        plaintext values in the same column, gated by a boolean flag.
        Only rows where the flag is TRUE are selected and processed; plaintext
        rows are never touched.

        The synthetic EncryptedType built below lets the same
        source-decryptor waterfall and idempotency logic from _re_encrypt_row
        apply.

        Two properties of extension storage rows shape this pass:

        * The encrypted payload's plaintext is an ASCII string: values are
          base64-encoded before encryption (see ``EncryptedBytesType`` in
          ``superset.extensions.storage.persistent_dao``), so the synthetic
          type uses a ``String`` underlying type. Building it on the column's
          ``LargeBinary`` type would break decryption: sqlalchemy_utils'
          ``EncryptedType`` resolves the decrypted value via
          ``underlying_type.python_type(...)``, i.e. ``bytes(str)``, which
          raises. The base64 layer round-trips verbatim through the
          decrypt/re-encrypt pair, so the stored bytes are unchanged in form.
        * User-scoped rows are encrypted under a key derived from the master
          secret and the user id, so the user id is selected alongside the
          value and each row's keys are derived from it (see ``_row_keys``).
          Shared rows (``user_fk`` NULL) use the master secret directly.
        """
        from flask_appbuilder import (  # pylint: disable=import-outside-toplevel
            Model as FABModel,
        )

        tables: dict[str, Any] = dict(FABModel.metadata.tables)
        for tname, tobj in self._db.metadata.tables.items():
            tables.setdefault(tname, tobj)

        table = tables.get(table_name)
        if table is None:
            logger.warning(
                "Conditional-encrypted table %s not found in metadata; skipping",
                table_name,
            )
            return

        pk_columns = [c.name for c in table.primary_key.columns]
        if not pk_columns:
            logger.warning(
                "Skipping %s: no primary key, cannot target rows for update",
                table_name,
            )
            return

        # Build a synthetic EncryptedType reflecting how data is currently
        # stored (current engine + current key).  _re_encrypt_row's
        # _target_type / _source_decryptors machinery then handles key rotation
        # and engine migration identically to any declared EncryptedType column.
        engine_name = current_app.config.get(
            "SQLALCHEMY_ENCRYPTED_FIELD_ENGINE", DEFAULT_ENCRYPTION_ENGINE_NAME
        )
        current_engine = resolve_encryption_engine(engine_name)

        has_user_fk = "user_fk" in table.columns
        extra_cols = ["user_fk"] if has_user_fk else []
        cols = ", ".join(pk_columns + [value_col] + extra_cols)
        rows = conn.execute(
            text(
                f"SELECT {cols} FROM {table_name} WHERE {flag_col} = true"  # noqa: S608
            )
        )
        for row in rows:
            user_fk = row._mapping.get("user_fk") if has_user_fk else None
            target_key, previous_key = self._row_keys(user_fk)
            enc_type = EncryptedType(
                String(),
                key=target_key if target_key is not None else self._secret_key,
                engine=current_engine,
            )
            self._re_encrypt_row(
                conn,
                row,
                table_name,
                {value_col: enc_type},
                pk_columns,
                stats,
                target_key=target_key,
                previous_key=previous_key,
            )

    def run(self) -> ReEncryptStats:
        """
        Re-encrypt every encrypted column in the ORM into the target form
        (current ``SECRET_KEY`` and, for an engine migration, the target
        engine).

        Returns per-value counts of re-encrypted, skipped (already in the
        target form), null, and failed (undecryptable) outcomes. If any
        failures occurred the transaction is rolled back by raising after the
        summary is logged, so partial re-encryption never commits.
        """
        encrypted_meta_info = self.discover_encrypted_fields()
        stats = ReEncryptStats()

        with self._db.engine.begin() as conn:
            logger.info("Collecting info for re encryption")
            for table_name, (table, columns) in encrypted_meta_info.items():
                pk_columns = [c.name for c in table.primary_key.columns]
                if not pk_columns:
                    logger.warning(
                        "Skipping %s: no primary key, cannot target rows for update",
                        table_name,
                    )
                    continue
                column_names = list(columns.keys())
                rows = self._select_columns_from_table(
                    conn, pk_columns, column_names, table_name
                )

                for row in rows:
                    self._re_encrypt_row(
                        conn, row, table_name, columns, pk_columns, stats
                    )

            for table_name, value_col, flag_col in CONDITIONAL_ENCRYPTED_TABLES:
                self._re_encrypt_conditional_table(
                    conn, table_name, value_col, flag_col, stats
                )

            logger.info(
                "Re-encryption summary: %d re-encrypted, %d skipped,"
                " %d null, %d failed",
                stats.re_encrypted,
                stats.skipped,
                stats.null,
                stats.failed,
            )
            if stats.failed:
                raise Exception(  # pylint: disable=broad-exception-raised
                    f"Re-encryption failed for {stats.failed} value(s); "
                    "transaction rolled back"
                )

        logger.info("All tables processed")
        return stats
