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
"""Shared base for the per-entity restore-version commands.

The three concrete commands (:mod:`superset.commands.chart.restore_version`,
:mod:`superset.commands.dashboard.restore_version`,
:mod:`superset.commands.dataset.restore_version`) differ only in:

* the model class they operate on
* the per-entity ``NotFoundError`` / ``ForbiddenError`` / ``UpdateFailedError``
  triplet they raise

Everything else — capture gate, lookup, editorship check, version-uuid
resolution, action-kind stamping, restore dispatch, transactional
boundary — lives here. Subclasses are pure declarations: the base builds
the ``@transaction`` wrapper at call time from the ``failed_exc``
ClassVar (mirroring ``BaseRestoreCommand``), so a new entity rollout
cannot forget the decorator.
"""

from __future__ import annotations

from functools import partial
from typing import Any, ClassVar
from uuid import UUID

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from sqlalchemy_continuum import version_class

from superset import security_manager
from superset.commands.base import BaseCommand
from superset.commands.exceptions import CommandInvalidError
from superset.exceptions import SupersetSecurityException
from superset.extensions import db
from superset.utils.decorators import on_error, transaction
from superset.versioning.baseline import OPERATION_DELETE
from superset.versioning.etag import raise_for_stale_write
from superset.versioning.queries import find_active_by_uuid, resolve_version
from superset.versioning.restore import (
    _find_target_version,
    restore_version,
    RestoreResult,
)
from superset.versioning.utils import capture_enabled


class BaseRestoreVersionCommand(BaseCommand):
    """Workflow for a non-destructive version restore on one entity.

    Subclasses declare the model class plus the three entity-specific
    exception ClassVars; the base owns the workflow and the transactional
    boundary.
    """

    #: Subclass overrides — the versioned model class (``Slice`` /
    #: ``Dashboard`` / ``SqlaTable``).
    model_cls: ClassVar[type]

    #: Subclass overrides — exception classes raised on the matching
    #: failure modes. ``not_found_exc`` covers "no such entity",
    #: "version_uuid not on this entity", and "capture disabled" (the
    #: route is inert under the kill-switch); the API handler maps each
    #: to HTTP 404. ``forbidden_exc`` covers the row-level editorship denial
    #: and the refusal to restore an externally managed entity (both HTTP
    #: 403). ``failed_exc`` wraps unexpected failures inside the transaction
    #: (HTTP 422).
    not_found_exc: ClassVar[type[Exception]]
    forbidden_exc: ClassVar[type[Exception]]
    failed_exc: ClassVar[type[Exception]]

    #: Optional subclass override — the domain error raised when the
    #: reverted identity (a dataset's physical table, a dashboard's slug)
    #: has been claimed by another active row since the snapshot. The API
    #: handler maps it to HTTP 422 with the exception's own message, the
    #: same answer the soft-delete restore gives for the same collision.
    conflict_exc: ClassVar[type[Exception] | None] = None

    #: Optional subclass override — the validation error raised when the
    #: snapshot fails a check the entity's update path also runs (a
    #: dashboard's native filter targets). The API handler maps it to HTTP
    #: 422 with the error's field-keyed messages, as the update endpoint
    #: answers the same failure.
    invalid_exc: ClassVar[type[CommandInvalidError] | None] = None

    def __init__(
        self,
        entity_uuid: UUID,
        version_uuid: UUID,
        *,
        enforce_if_match: bool = False,
    ) -> None:
        """
        :param enforce_if_match: Check the request's ``If-Match`` header
            against the entity's live version once the entity is locked, and
            raise :class:`~superset.versioning.etag.StaleEntityError` when it
            no longer matches. The REST endpoint sets it when the request
            carries the header; callers without a request (MCP tools) leave
            it off.
        """
        self._uuid = entity_uuid
        self._version_uuid = version_uuid
        self._enforce_if_match = enforce_if_match

    def run(self) -> RestoreResult:
        # Build the transactional wrapper at call time so ``on_error`` can
        # reference ``self.failed_exc`` — a per-subclass ClassVar that
        # isn't available when this method is defined on the base (same
        # pattern and rationale as ``BaseRestoreCommand.run``).
        # ``catches`` widens past the SQLAlchemyError default so the
        # restore engine's fail-closed registry guard (``LookupError``
        # for a model missing from ``_RESTORE_RELATIONS``) maps to
        # ``failed_exc`` → 422 instead of a raw 500. The
        # tuple is deliberately this narrow: other non-SQLAlchemy
        # exceptions must keep passing through untouched for the
        # endpoint to map explicitly.
        @transaction(
            on_error=partial(
                on_error,
                catches=(SQLAlchemyError, LookupError),
                reraise=self.failed_exc,
            )
        )
        def _perform() -> RestoreResult:
            # The decorator owns commit/rollback but does not begin a SQLAlchemy
            # transaction. Bind capture authorization to the same transaction
            # as the restore writes, including before the first lookup query.
            session: Session = db.session()
            if not session.in_transaction():
                session.begin()
            return self._do_restore()

        return _perform()

    def _lock_dependencies(self, entity: Any) -> None:
        """Lock rows the restore depends on that must precede the entity's
        own lock. Subclasses override; the default locks nothing."""

    def _do_restore(self) -> RestoreResult:
        entity = self.validate()
        self._lock_dependencies(entity)

        # Re-read the live row under a FOR UPDATE lock, refreshing the
        # in-memory entity (``populate_existing``) from the *current committed*
        # state, and re-assert it is still active (``deleted_at IS NULL``). A
        # single locking query closes four races opened between validate()'s
        # unlocked read and the revert:
        #   * a concurrent content edit — a plain, non-locking read (bare
        #     refresh()) returns the transaction's first-read snapshot on
        #     MySQL/InnoDB REPEATABLE READ and would silently drop the edit
        #     from the revert UPDATE;
        #   * a concurrent hard delete — the row is gone, so the query returns
        #     None;
        #   * a concurrent soft delete — column loads (get()/refresh()) bypass
        #     the global active-row filter, so without the explicit
        #     ``deleted_at IS NULL`` predicate the revert would resurrect an
        #     archived entity and report success;
        #   * a concurrent hard delete followed by integer-id REUSE — the new
        #     row carries a different uuid, so pinning the lock to
        #     ``(id, uuid)`` (the same defense ``restore_version`` applies to
        #     the version lookup) reads it as absent. Pinned by ``id`` alone,
        #     ``populate_existing`` would swap ``entity`` to the stranger and
        #     ``restore_version``'s uuid check would raise ``ValueError`` — a
        #     500, not the documented 404.
        # A None result (hard- or soft-deleted) is surfaced as the documented
        # 404 — not the transaction wrapper's generic 422, and not via a
        # refresh() whose missing-row failure is a hard-to-catch
        # InvalidRequestError. This is the pessimistic (serialise) half; the
        # optional If-Match check below is the optimistic half, which *detects*
        # a concurrent edit the client never saw.
        #
        # This is deliberately its own formulation rather than
        # ``versioning.api_helpers.lock_entity_for_update`` (the conditional-
        # write PUT path): that helper locks ``select(model.id)`` by id alone
        # and returns nothing, whereas restore must also RELOAD the locked
        # row's content (``populate_existing``), assert the active-row
        # predicate, and pin the uuid. Both lock the same primary-key row, so
        # the two paths still serialise against each other; only the extra
        # needs of restore live here.
        entity = (
            db.session.query(self.model_cls)
            .populate_existing()
            # Disable eager loaders before FOR UPDATE. A ``lazy="subquery"``
            # relationship (e.g. ``Slice.table``) wraps the primary query into
            # ``SELECT DISTINCT … FOR UPDATE`` to fetch its related rows, and
            # Postgres rejects ``FOR UPDATE`` with ``DISTINCT``. We only need the
            # locked row's own columns here; relationships load lazily after.
            .enable_eagerloads(False)
            .filter_by(id=entity.id, uuid=self._uuid, deleted_at=None)
            .with_for_update()
            .one_or_none()
        )
        if entity is None:
            raise self.not_found_exc()
        live = self._before_revert(entity)

        if self._enforce_if_match:
            self._raise_for_stale_entity(entity)

        resolved = resolve_version(
            self.model_cls, self._uuid, self._version_uuid, entity=entity
        )
        if resolved is None:
            raise self.not_found_exc()
        version_number, transaction_id = resolved
        # Fetch the target snapshot once, here, and hand the same row to
        # both the identity check and the restore engine — neither should
        # re-query it. ``resolve_version`` matched a row on the same
        # ``(id, uuid)`` predicate, so a missing row here means it was
        # pruned in between: fail closed with not-found rather than
        # skipping the check. A DELETE row is never a valid target; the
        # engine reports it as not-found, so the identity check must not
        # pre-empt that with a conflict.
        ver_cls = version_class(self.model_cls)
        snapshot = (
            db.session.query(ver_cls)
            .filter(
                ver_cls.id == entity.id,
                ver_cls.uuid == self._uuid,
                ver_cls.transaction_id == transaction_id,
            )
            .one_or_none()
        )
        if snapshot is None:
            raise self.not_found_exc()
        if snapshot.operation_type != OPERATION_DELETE:
            self._validate_snapshot(entity, snapshot)

        # Stamp the transaction so the change-record listener writes
        # ``action_kind='restore'`` and the ``__meta__`` headline — the
        # activity feed renders the restore as "Restored to version N",
        # not an ordinary save. Contract documented in
        # ``versioning/changes/listener.py`` (import/clone stamp the same
        # way); the listener pops both keys after use.
        # pylint: disable=import-outside-toplevel
        # Local import: the changes package bootstraps the versioning
        # listener graph; see its module docstring for the init-order
        # rationale.
        from superset.versioning.changes import (
            ACTION_KIND_KEY,
            ACTION_KIND_RESTORE,
            ACTION_META_KEY,
            build_action_headline,
            ENTITY_KIND_BY_CLASS_NAME,
        )

        db.session.info[ACTION_KIND_KEY] = ACTION_KIND_RESTORE
        entity_kind = ENTITY_KIND_BY_CLASS_NAME.get(self.model_cls.__name__)
        if entity_kind is not None:
            db.session.info[ACTION_META_KEY] = build_action_headline(
                entity_kind,
                entity.id,
                {
                    "version_uuid": str(self._version_uuid),
                    "version_number": version_number,
                },
            )

        result = restore_version(
            self.model_cls,
            self._uuid,
            transaction_id,
            entity=entity,
            target_version=snapshot,
        )
        if result is None:
            # Race: the target version row was pruned, or the entity deleted,
            # between resolve and the engine's re-check. (A hard/soft delete
            # before the lock is already caught by the locking query above;
            # this covers the narrower window after it.)
            raise self.not_found_exc()
        self._after_revert(entity, live)
        return result

    def _validate_snapshot(self, entity: Any, snapshot: Any) -> None:
        """Refuse the restore based on the snapshot about to be applied.

        Runs after the version resolves and before anything is written, so
        a refusal leaves the live row untouched. Subclasses override to
        re-check invariants the snapshot could break (a dataset's physical
        table, a dashboard's slug); the default checks nothing. The check
        belongs here rather than in ``_after_revert``: the revert flushes,
        so a colliding identity would surface as an opaque IntegrityError
        before any post-revert check could run. ``snapshot`` is the target
        version row, fetched once by the base and shared with the engine.
        """

    def _before_revert(self, entity: Any) -> Any:
        """What ``_after_revert`` needs from the live row, read under its lock.
        Subclasses override; the default reads nothing."""
        return None

    def _after_revert(self, entity: Any, live: Any) -> None:
        """Check the reverted ``entity`` before the restore commits; raising
        rolls the whole restore back. Subclasses override; the default checks
        nothing."""

    def _raise_for_stale_entity(self, entity: Any) -> None:
        """Refuse the restore when the request's ``If-Match`` is stale.

        Runs after the entity's row lock, so no other writer can move the
        live version between this check and the revert. The validator is the
        same one the dataset PUT compares (``concurrency_token_from`` over a
        locking read of the live transaction id), so an ``ETag`` read from
        any versioning endpoint or PUT response round-trips here.
        """
        # pylint: disable=import-outside-toplevel
        # Local import: api_helpers pulls the DAO/schema graph this module
        # otherwise stays out of at import time.
        from superset.versioning.api_helpers import (
            concurrency_token_from,
            current_entity_version_info,
        )

        raise_for_stale_write(
            concurrency_token_from(
                current_entity_version_info(
                    self.model_cls,
                    entity.id,
                    self._uuid,
                    lock_for_stale_check=True,
                )
            )
        )

    def validate(self) -> Any:
        # With capture off, Continuum's write listeners are detached: a
        # revert would mutate the live entity with NO new version row —
        # a destructive, untracked write. The whole restore surface is
        # therefore inert under the kill-switch (404, indistinguishable from
        # "no such version"). Existing history remains readable.
        if not capture_enabled(db.session()):
            raise self.not_found_exc()
        entity = find_active_by_uuid(self.model_cls, self._uuid)
        if entity is None:
            raise self.not_found_exc()
        try:
            security_manager.raise_for_editorship(entity)
        except SupersetSecurityException as ex:
            raise self.forbidden_exc() from ex
        # Restore is withheld from externally managed entities: their source of
        # truth lives outside Superset and would overwrite the restore on the
        # next sync (documented in version-history.mdx). This must be enforced
        # server-side, not only in the browser — an authorized editor could
        # otherwise call the endpoint directly. Raised as forbidden_exc (HTTP
        # 403); FAB's response_403 returns a fixed ``{"message": "Forbidden"}``
        # body with no reason detail, identical to the editorship denial above,
        # so the refusal discloses nothing but also can't be distinguished from
        # a permission denial.
        if entity.is_managed_externally:
            raise self.forbidden_exc()
        # ``raise_for_editorship`` authorizes editing *this* entity, but the
        # snapshot being restored can bind a different data source than the
        # live entity currently does. The create/update path re-runs a
        # data-access check on the submitted content for exactly this reason;
        # the restore path applies the same check to the snapshot's content,
        # so a restore cannot reach data an equivalent update would refuse.
        self._validate_restore_access(entity)
        return entity

    def _resolve_target_version(self, entity: Any) -> Any | None:
        """Return the version row the restore would apply, or ``None``.

        Resolves ``version_uuid`` to its stable ``transaction_id`` and loads
        the snapshot row, reusing the same ``(id, uuid)`` pinning and
        DELETE-row exclusion as the restore write path. Subclasses read the
        snapshot's stored fields to re-authorize the content being restored.
        Returns ``None`` when the version does not resolve (the restore will
        then surface the documented 404); a DELETE target is likewise treated
        as nothing to authorize.
        """
        resolved = resolve_version(
            self.model_cls, self._uuid, self._version_uuid, entity=entity
        )
        if resolved is None:
            return None
        _, transaction_id = resolved
        return _find_target_version(self.model_cls, entity, transaction_id)

    def _validate_restore_access(self, entity: Any) -> None:
        """Re-authorize data access to the content being restored.

        The base is a no-op; entities whose stored content binds a data
        source (datasets, charts) override this to run the same data-access
        check their create/update command applies, against the snapshot's
        values rather than the live entity's.
        """
