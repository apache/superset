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
"""
Celery task that exports every row a chart's or a SQL Lab query's SQL returns
to a CSV file, uploads it to the configured export storage (see
``EXPORT_STORAGE``), and records a download link (see
``superset.data_export.links``) that is emailed to the requesting user and
resolved by polling ``GET /api/v1/data_export/status/<job_id>/``.

Neither ``ROW_LIMIT`` nor ``SQL_MAX_ROW`` is applied: the point of this path
is to be the one export that is not bounded by them. What *is* bounded is the
task's own execution budget (``FULL_DATA_EXPORT_SOFT_TIME_LIMIT``), and the
export's memory: rows are fetched in batches from a server-side cursor and
appended to a file on disk, so a worker's footprint does not grow with the
size of the result.

The query runs under the requesting user, and its SQL is generated here
rather than carried through the broker, so the export sees exactly the
datasets and row-level-security rules they would see on screen.
"""

from __future__ import annotations

import contextlib
import logging
import os
import tempfile
import threading
import uuid
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from typing import Any

import humanize
from celery.exceptions import SoftTimeLimitExceeded
from flask import current_app, Flask, has_request_context
from flask_babel import gettext as __, lazy_gettext as _
from flask_babel.speaklater import LazyString

from superset import security_manager
from superset.commands.distributed_lock.release import ReleaseDistributedLock
from superset.data_export import email
from superset.data_export.formats import content_type, resolve_format
from superset.data_export.links import LINKS
from superset.data_export.sources import FullExportSource, resolve_source
from superset.data_export.storage import is_full_export_available, resolve_object_key
from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
from superset.exceptions import SupersetErrorException, SupersetException
from superset.extensions import celery_app, event_logger
from superset.utils.core import override_user
from superset.utils.export_links import STATUS_READY

logger = logging.getLogger(__name__)

# Defaults for the decorator, which is evaluated at import time and so cannot
# read config. The enqueueing API passes the configured
# ``FULL_DATA_EXPORT_SOFT_TIME_LIMIT`` / ``FULL_DATA_EXPORT_HARD_TIME_LIMIT``
# per call, which is what actually takes effect.
DEFAULT_SOFT_TIME_LIMIT = 3600
DEFAULT_HARD_TIME_LIMIT = 3660

# Namespace for the per-user+target in-flight lock the API acquires before
# enqueue and this task releases when it settles. The lock uses the shared,
# atomic DistributedLock backend (Redis when configured, the metadata DB
# otherwise) so it actually synchronizes across the web server and workers --
# unlike a plain cache, which is a no-op under the default ``NullCache``.
EXPORT_LOCK_NAMESPACE = "full_data_export"

# Lazy: these reach the requester's failure email and the polling toast, and
# an eager constant is resolved at import time and frozen in whatever locale
# the worker booted in. Coerced with ``str()`` where they are used.
_GENERIC_FAILURE_MESSAGE: LazyString = _(
    "An error occurred while generating the file. Please try again, or "
    "contact your administrator if the problem persists."
)
_TIMEOUT_FAILURE_MESSAGE: LazyString = _(
    "The export took too long to finish and was stopped. Try narrowing the "
    "query, or ask an administrator to raise the export time limit."
)


def export_lock_params(user_id: int, kind: str, target: str) -> dict[str, Any]:
    """Key parameters identifying the per-user+target in-flight lock.

    ``target`` is whatever identifies the thing being exported within its kind
    (a chart id, a SQL Lab client id), so one user can export two different
    charts at once but cannot queue the same one twice.
    """
    return {"user_id": user_id, "kind": kind, "target": target}


def release_lock(lock_params: dict[str, Any], lock_token: str | None) -> None:
    """Release the in-flight lock, best effort: its TTL is the backstop.

    The token is compared on delete, so a task that outlived the TTL cannot
    free the lock of whoever acquired it next.
    """
    try:
        ReleaseDistributedLock(
            EXPORT_LOCK_NAMESPACE, lock_params, token=lock_token
        ).run()
    except Exception:  # pylint: disable=broad-except
        logger.exception("Failed to release in-flight full export lock %s", lock_params)


def _link_ttl() -> int:
    return int(current_app.config["FULL_DATA_EXPORT_LINK_TTL_SECONDS"])


def _mark_running(job_id: str) -> None:
    """Tell pollers execution has begun (vs. queued); best-effort, the export
    must not fail over a status write."""
    try:
        hard_limit = int(current_app.config["FULL_DATA_EXPORT_HARD_TIME_LIMIT"])
        # Naive local time: KeyValueEntry.is_expired() compares against naive
        # datetime.now(), like every other writer into this store.
        LINKS.mark_export_running(
            uuid.UUID(job_id), datetime.now() + timedelta(seconds=hard_limit + 300)
        )
    except Exception:  # pylint: disable=broad-except
        logger.exception("Failed to record running status for %s", job_id)


def _too_large(max_bytes: int) -> SupersetErrorException:
    """The refusal for an export that outgrew ``FULL_DATA_EXPORT_MAX_BYTES``.

    A 4xx, so ``_actionable_reason`` puts it in the failure email: the size
    ceiling is something the requester can work with, by narrowing the query
    or asking for a higher one.
    """
    return SupersetErrorException(
        SupersetError(
            message=__(
                "This export grew past the %(limit)s this server allows for a "
                "single full export, so it was stopped. Narrow the query, or "
                "ask an administrator to raise the limit.",
                limit=humanize.naturalsize(max_bytes),
            ),
            error_type=SupersetErrorType.GENERIC_COMMAND_ERROR,
            level=ErrorLevel.ERROR,
        ),
        status=400,
    )


def _actionable_reason(error: BaseException) -> str | None:
    """The requester-facing explanation for ``error``, if it has one.

    A ``SupersetErrorException`` raised with a 4xx status is something the
    requester can act on (e.g. a query whose row cap cannot be removed), so
    its message is worth repeating back. Everything else stays generic rather
    than leaking an internal error into an email.
    """
    if isinstance(error, SupersetErrorException) and 400 <= error.status < 500:
        return str(error.error.message)
    return None


def _handle_failure(  # pylint: disable=too-many-arguments
    *,
    job_id: str,
    user_email: str | None,
    label: str,
    requested_at: datetime,
    message: str,
    reason: str | None,
) -> None:
    """Notify the requester their export failed and record it.

    Recorded for pollers first: on a soft timeout only the gap to the hard
    limit remains, and a slow SMTP send must not cost them the status.
    """
    # A soft time limit can land after the upload and its link were recorded;
    # replacing that record would strand a file that is already downloadable.
    try:
        current = LINKS.get_export_status(uuid.UUID(job_id))
    except Exception:  # pylint: disable=broad-except
        logger.exception("Failed to read export status for %s", job_id)
        current = None
    if current and current.get("status") == STATUS_READY:
        logger.warning(
            "Full data export %s completed before its failure was handled; "
            "keeping the download link",
            job_id,
        )
        return
    try:
        LINKS.mark_export_failed(
            uuid.UUID(job_id),
            reason or message,
            datetime.now() + timedelta(seconds=_link_ttl()),
        )
    except Exception:  # pylint: disable=broad-except
        logger.exception("Failed to record export failure status for %s", job_id)
    if user_email:
        try:
            email.send_export_email(
                user_email,
                email.build_subject(label, success=False),
                email.build_failure_email(label, requested_at, reason),
            )
        except Exception:  # pylint: disable=broad-except
            logger.exception("Failed to send full export failure email")


def _audit(
    *,
    action: str,
    job_id: str,
    user_id: int,
    source: FullExportSource | None,
    kind: str,
    duration: timedelta,
    **extra: Any,
) -> None:
    """Record the export in the audit log.

    Written from the worker because the row count -- the one number an
    operator reviewing an uncapped export actually wants -- is only known once
    the file is complete. The request that queued the job is logged separately,
    by the endpoint's own ``log_this_with_context``.

    The acting user is established here, freshly read, rather than relied on
    from the caller. The event logger takes the user from ``flask.g``, and its
    own fallback needs a request context, which a worker has none of; so a
    user that is missing, detached or expired is logged as no user at all,
    silently. Every write reaching this point happens either after the
    export's own session has committed and closed (which expires the instance
    resolved at the start of the task) or after ``override_user`` has exited,
    so re-reading is what keeps a "who" on the row.

    Best effort: an export that succeeded must not be reported as failed
    because the log write did.
    """
    try:
        with override_user(_resolve_user(user_id), force=True):
            event_logger.log_with_context(
                action=action,
                duration=duration,
                include_request_data=False,
                job_id=job_id,
                export_kind=kind,
                export_label=source.label if source else None,
                **(source.audit if source else {}),
                **extra,
            )
    except Exception:  # pylint: disable=broad-except
        logger.exception("Failed to write the audit log entry for export %s", job_id)


def _resolve_user(user_id: int) -> Any:
    user = security_manager.get_user_by_id(user_id)
    if user is None:
        # The requester was deleted while the job sat queued. Running the
        # query as nobody would run it unfiltered, so refuse.
        raise SupersetException(f"User {user_id} no longer exists")
    return user


def _soft_time_limit(task: Any) -> float:
    """The soft limit, in seconds, this run will actually be stopped at.

    ``request.timelimit`` carries ``(hard, soft)`` when the caller or the
    worker overrode the task's own limits, with either entry possibly unset.
    """
    limits = getattr(task.request, "timelimit", None)
    soft = limits[1] if limits and len(limits) > 1 else None
    if not soft:
        soft = getattr(task, "soft_time_limit", None)
    return float(soft or DEFAULT_SOFT_TIME_LIMIT)


def _cancel_export_query(
    source: FullExportSource, user_id: int, app: Flask, done: threading.Event
) -> None:
    """Stop the export's warehouse query on behalf of whoever gave up.

    Closing the connection as the stack unwinds does not stop the query on
    every engine, and the export itself cannot do this: when its time runs out
    it may be waiting on the warehouse or suspended inside the writer, and an
    exception raised in either place reaches neither.

    Runs as the requester and inside a request context, which a per-user OAuth2
    or impersonating connection needs to open the fresh connection the cancel
    is sent on. Called from a worker thread as well as from the task's own
    soft-limit handler, so it pushes contexts of its own rather than assuming
    the caller's.

    ``done`` keeps the two paths from both cancelling a query that is already
    gone. Only a cancel that reached one sets it: the timer is armed when the
    job starts, so a warehouse that takes the whole limit to connect leaves it
    firing with nothing to cancel, and that must not use up the soft-limit
    handler's turn. It is set without locking, which at worst costs a second
    cancel -- declined by the engine and logged.
    """
    if done.is_set():
        return
    with contextlib.suppress(Exception):
        with app.app_context(), app.test_request_context():
            with override_user(_resolve_user(user_id), force=True):
                if source.command.cancel_running_query():
                    done.set()


@celery_app.task(
    name="export_full_data",
    bind=True,
    soft_time_limit=DEFAULT_SOFT_TIME_LIMIT,
    time_limit=DEFAULT_HARD_TIME_LIMIT,
    max_retries=0,
)
def export_full_data(  # noqa: C901  # pylint: disable=too-many-locals,too-many-statements
    self: Any,  # pylint: disable=unused-argument
    kind: str,
    payload: dict[str, Any],
    user_id: int,
    job_id: str,
    lock_params: dict[str, Any] | None = None,
    lock_token: str | None = None,
) -> None:
    """
    Export every row of a chart's or a SQL Lab query's result to a CSV and
    record a download link.

    :param kind: ``"chart"`` or ``"query"`` (see ``superset.data_export.sources``)
    :param payload: the JSON description of what to export, rebuilt into a
        streaming command inside this task
    :param user_id: the requesting user; the query runs with their permissions
    :param job_id: correlation id, also the Celery task id and storage object name
    :param lock_params: the API's in-flight lock key, released when the task
        settles
    :param lock_token: the API's lock acquisition token, matched on release so
        a task that outlives the TTL cannot free a later holder's lock
    """
    requested_at = datetime.now(tz=timezone.utc)
    started_at = datetime.now()
    user: Any = None
    source: FullExportSource | None = None
    # From the payload, so a job that fails before resolve_source succeeds --
    # its dataset deleted while it sat queued, say -- still names what it was.
    label = str(payload.get("label") or "")
    tmp_path: str | None = None
    rows_written = 0
    bytes_written = 0
    cancelled = threading.Event()
    # Set when the soft limit is reached, by whichever path notices. The
    # timer's cancel usually makes the driver raise before Celery's signal
    # arrives, and what surfaces then is the warehouse reporting a cancelled
    # statement -- indistinguishable, by its type, from a query that failed on
    # its own.
    timed_out = threading.Event()
    cancel_timer: threading.Timer | None = None
    # Captured here, not read inside the closures: the timer's thread has no
    # app context to read it from.
    flask_app = current_app._get_current_object()  # noqa: SLF001  # pylint: disable=protected-access
    max_bytes: int | None = current_app.config["FULL_DATA_EXPORT_MAX_BYTES"]

    user_email: str | None = None

    def progress(rows: int, written: int) -> None:
        nonlocal rows_written, bytes_written
        rows_written, bytes_written = rows, written
        # Checked as the file is written, not after: the ceiling exists to
        # bound the worker's disk, and a file already on it has spent what the
        # ceiling was there to save. Nothing is uploaded, so the requester
        # never gets a partial export -- the ``finally`` below removes it.
        if max_bytes is not None and written > max_bytes:
            raise _too_large(max_bytes)

    def on_soft_limit() -> None:
        """Stop the query, on the timer's thread, and record why."""
        timed_out.set()
        if source is not None:
            _cancel_export_query(source, user_id, flask_app, cancelled)

    def settle_failure(
        status: str, message: str, reason: str | None, error_type: str | None = None
    ) -> None:
        """Record the failure and tell the requester.

        ``_audit`` establishes the acting user itself, which these handlers
        need: they run after ``override_user`` has exited.
        """
        _audit(
            action="full_data_export",
            job_id=job_id,
            user_id=user_id,
            source=source,
            kind=kind,
            duration=datetime.now() - started_at,
            row_count=rows_written,
            byte_count=bytes_written,
            status=status,
            **({"error_type": error_type} if error_type else {}),
        )
        _handle_failure(
            job_id=job_id,
            user_email=user_email,
            label=label,
            requested_at=requested_at,
            message=message,
            reason=reason,
        )

    def settle_timeout() -> None:
        """Record an export the clock stopped, and make sure its query is too.

        The failure is recorded before the cancel: cancelling opens a fresh
        warehouse connection, and a connect that stalls past the minute left
        before the hard limit would leave the job reading "running" to its
        poller with no email sent. The timer has usually cancelled already, in
        which case this cancel returns without doing anything.
        """
        logger.warning(
            "Full data export %s timed out after %s rows", job_id, rows_written
        )
        settle_failure(
            "timeout",
            str(_TIMEOUT_FAILURE_MESSAGE),
            str(_TIMEOUT_FAILURE_MESSAGE),
        )
        if source is not None:
            _cancel_export_query(source, user_id, flask_app, cancelled)

    try:
        _mark_running(job_id)
        # Resolve the user inside the protected block: if this raises, the
        # ``finally`` below must still release the lock the API acquired, and
        # the failure must still be recorded for pollers.
        user = _resolve_user(user_id)
        # Read now, while the instance is still attached: the export's own
        # session commits and closes part-way through, which expires and
        # detaches it, so touching ``user.email`` afterwards raises.
        user_email = getattr(user, "email", None)
        with (
            # A worker has no originating request, and one is needed to build
            # the OAuth2 redirect URI -- without it a per-user OAuth2
            # connection falls back to the connection's stored credential
            # rather than the requester's token. Same reason SQL Lab's worker
            # fabricates one (``superset.sql_lab``); the conditional keeps a
            # nested context from replacing a real Flask session, which RLS
            # Jinja macros read.
            nullcontext()
            if has_request_context()
            else current_app.test_request_context(),
            override_user(user, force=False),
        ):
            if not is_full_export_available():
                # The API only queues when this holds, so reaching it here
                # means EXPORT_STORAGE was cleared after the job was enqueued
                # (or the task was invoked directly). Fail with a clear
                # message instead of an opaque storage-SDK error.
                raise SupersetException(
                    "Full data exports are not configured on this server: "
                    "EXPORT_STORAGE needs both a 'bucket' and a 'backend' "
                    "(e.g. superset.utils.s3.S3ExportStorage())."
                )

            # Resolved before anything is written: an unknown format must
            # fail the job rather than produce a file in the wrong one.
            export_format = resolve_format(payload.get("format"))
            chunk_size = int(current_app.config["FULL_DATA_EXPORT_CHUNK_SIZE"])
            source = resolve_source(kind, payload, chunk_size, progress)
            label = source.label
            # Re-check access here, not only at request time: the job may have
            # sat queued while the user's roles, the dataset's permissions or
            # its RLS rules changed.
            source.command.validate()

            # Celery delivers the soft limit as a signal, and a Python signal
            # handler only runs between bytecodes: a worker blocked inside the
            # driver waiting on the warehouse does not see it until the
            # statement returns. A query that produces no rows before the hard
            # limit is therefore killed outright, with nothing having asked the
            # warehouse to stop. This timer fires on a thread of its own, which
            # nothing blocks, and the cancel it sends is what makes the
            # driver's call return at all.
            cancel_timer = threading.Timer(
                max(
                    _soft_time_limit(self)
                    - (datetime.now() - started_at).total_seconds(),
                    0,
                ),
                on_soft_limit,
            )
            cancel_timer.daemon = True
            cancel_timer.start()

            file_descriptor, tmp_path = tempfile.mkstemp(
                suffix=f".{export_format.extension}", prefix=f"full-export-{job_id}-"
            )
            os.close(file_descriptor)
            export_format.write(source, tmp_path)

            storage_config = current_app.config["EXPORT_STORAGE"]
            storage_backend = storage_config["backend"]
            bucket = storage_config["bucket"]
            key = resolve_object_key(source.kind, job_id, export_format.extension)
            storage_backend.upload_file(tmp_path, bucket, key)

            ttl = _link_ttl()
            # Naive local time to match KeyValueEntry.is_expired().
            expires_at = datetime.now() + timedelta(seconds=ttl)
            backend_cls = type(storage_backend)
            download_url = LINKS.create_download_link(
                uuid.UUID(job_id),
                bucket,
                key,
                expires_at,
                backend=f"{backend_cls.__module__}.{backend_cls.__qualname__}",
                filename=f"{source.filename}.{export_format.extension}",
                mimetype=content_type(export_format),
                row_count=rows_written,
            )

            _audit(
                action="full_data_export",
                job_id=job_id,
                user_id=user_id,
                source=source,
                kind=kind,
                duration=datetime.now() - started_at,
                row_count=rows_written,
                byte_count=os.path.getsize(tmp_path),
                export_format=export_format.name,
                status="success",
            )

            if user_email:
                try:
                    email.send_export_email(
                        user_email,
                        email.build_subject(label, success=True),
                        email.build_success_email(
                            label=label,
                            download_url=download_url,
                            row_count=rows_written,
                            requested_at=requested_at,
                            # Stored naive-local to match is_expired(); the
                            # email labels its timestamps "UTC", so convert.
                            expires_at=expires_at.astimezone(timezone.utc),
                            ttl_seconds=ttl,
                            format_label=export_format.label,
                            partial_note=payload.get("partial_note"),
                        ),
                    )
                except Exception:  # pylint: disable=broad-except
                    # The file is uploaded and the link recorded; a send
                    # failure must not trigger a misleading failure email.
                    logger.exception("Failed to send full export success email")
    except SoftTimeLimitExceeded:
        settle_timeout()
        raise
    except Exception as ex:
        if timed_out.is_set():
            # The timer's cancel landed first, so what reached here is the
            # warehouse reporting the statement it stopped -- the export ran
            # out of time, whatever the driver called the error.
            settle_timeout()
            raise
        logger.exception("Full data export %s failed", job_id)
        settle_failure(
            "error",
            str(_GENERIC_FAILURE_MESSAGE),
            _actionable_reason(ex),
            error_type=type(ex).__name__,
        )
        raise
    finally:
        if cancel_timer is not None:
            cancel_timer.cancel()
        if lock_params is not None:
            release_lock(lock_params, lock_token)
        if tmp_path and os.path.exists(tmp_path):
            os.remove(tmp_path)
