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
"""The worker side of a full data export: file, upload, link, email, log."""

from __future__ import annotations

import os
import threading
import uuid
from types import SimpleNamespace
from typing import Any, Callable, Iterator
from unittest.mock import MagicMock, patch

import pytest
from celery.exceptions import SoftTimeLimitExceeded
from flask import current_app, g, has_request_context
from pytest_mock import MockerFixture

from superset.data_export.sources import FullExportSource, KIND_CHART
from superset.exceptions import SupersetErrorException
from superset.tasks.export_full_data import export_full_data
from superset.utils.export_links import STATUS_READY

MODULE = "superset.tasks.export_full_data"
JOB_ID = "00000000-0000-0000-0000-0000000000ab"
LOCK_PARAMS = {"user_id": 7, "kind": KIND_CHART, "target": "slice:1"}
# The API's lock acquisition token, compared on release.
LOCK_TOKEN = "acquisition-1"  # noqa: S105


class FakeCommand:
    """A streaming command that yields fixed chunks and reports progress."""

    def __init__(
        self,
        chunks: list[str] | None = None,
        rows: int = 3,
        error: BaseException | None = None,
    ) -> None:
        self.chunks = chunks if chunks is not None else ["a,b\n", "1,2\n"]
        self.rows = rows
        self.error = error
        self.progress: Any = None
        self.validated = False
        # What each cancel saw, so a test can tell a cancel that ran as the
        # requester inside a request context from one that merely ran.
        self.cancels: list[dict[str, Any]] = []
        self.on_cancel: Callable[[], None] | None = None
        # What the cancel reports back: False stands for "nothing was
        # running", which is what a timer firing before the statement was
        # submitted sees.
        self.cancel_result = True
        self.stream_factory: Callable[[], Iterator[str]] | None = None

    def validate(self) -> None:
        self.validated = True

    def cancel_running_query(self) -> bool:
        self.cancels.append(
            {"user": g.get("user"), "request_context": has_request_context()}
        )
        if self.on_cancel is not None:
            self.on_cancel()
        return self.cancel_result

    def run(self) -> Any:
        if self.stream_factory is not None:
            return self.stream_factory

        def stream() -> Iterator[str]:
            if self.error is not None:
                raise self.error
            for chunk in self.chunks:
                yield chunk
            if self.progress:
                self.progress(self.rows, sum(len(c) for c in self.chunks))

        return stream


@pytest.fixture
def storage() -> Iterator[MagicMock]:
    backend = MagicMock()
    with patch.dict(
        current_app.config,
        {
            "EXPORT_STORAGE": {"bucket": "b", "backend": backend},
            "CELERY_CONFIG": {},
            "FULL_DATA_EXPORT_KEY_PREFIX": "data-exports/",
        },
    ):
        yield backend


@pytest.fixture
def worker(mocker: MockerFixture, storage: MagicMock) -> dict[str, Any]:
    """A worker with a resolvable user, a fake command and no real IO."""
    user = MagicMock(email="analyst@example.com")
    mocker.patch(f"{MODULE}.security_manager.get_user_by_id", return_value=user)
    command = FakeCommand()
    source = FullExportSource(
        kind=KIND_CHART,
        label="Sales by region",
        command=command,  # type: ignore[arg-type]
        audit={"slice_id": 1},
    )

    def resolve(
        kind: str, payload: dict[str, Any], chunk_size: int, progress: Any
    ) -> FullExportSource:
        command.progress = progress
        return source

    mocker.patch(f"{MODULE}.resolve_source", side_effect=resolve)
    return {
        "user": user,
        "command": command,
        "source": source,
        "storage": storage,
        "links": mocker.patch(f"{MODULE}.LINKS"),
        "email": mocker.patch(f"{MODULE}.email"),
        # MagicMock, not the AsyncMock ``patch`` infers here: an AsyncMock
        # records the call but never runs a side effect, so anything asserting
        # on what happens *during* the log write would silently pass.
        "event_logger": mocker.patch(f"{MODULE}.event_logger", new_callable=MagicMock),
        "release": mocker.patch(f"{MODULE}.release_lock"),
    }


def _run(payload: dict[str, Any] | None = None) -> None:
    export_full_data(
        kind=KIND_CHART,
        payload=payload if payload is not None else {"label": "Sales by region"},
        user_id=7,
        job_id=JOB_ID,
        lock_params=LOCK_PARAMS,
        lock_token=LOCK_TOKEN,
    )


def test_a_successful_export_uploads_the_file_it_wrote(
    worker: dict[str, Any],
) -> None:
    _run()

    local_path, bucket, key = worker["storage"].upload_file.call_args.args
    assert bucket == "b"
    assert key == f"data-exports/chart/{JOB_ID}.csv"
    # The temp file is removed once uploaded, so its content is asserted
    # through what the fake storage was handed.
    assert local_path.endswith(".csv")


def test_the_file_holds_every_chunk_the_query_streamed(
    worker: dict[str, Any],
) -> None:
    """The one thing the export exists to get right."""
    written: dict[str, bytes] = {}

    def capture(local_path: str, bucket: str, key: str) -> None:
        with open(local_path, "rb") as handle:
            written["body"] = handle.read()

    worker["storage"].upload_file.side_effect = capture
    worker["command"].chunks = ["col\n", "1\n", "2\n", "3\n"]

    with patch.dict(current_app.config, {"CSV_EXPORT": {"encoding": "utf-8"}}):
        _run()

    assert written["body"] == b"col\n1\n2\n3\n"


def test_the_file_is_encoded_with_the_configured_csv_encoding(
    worker: dict[str, Any],
) -> None:
    """A codec with a preamble must write its byte order mark once, not once
    per chunk."""
    written: dict[str, bytes] = {}

    def capture(local_path: str, bucket: str, key: str) -> None:
        with open(local_path, "rb") as handle:
            written["body"] = handle.read()

    worker["storage"].upload_file.side_effect = capture
    worker["command"].chunks = ["col\n", "1\n"]

    with patch.dict(current_app.config, {"CSV_EXPORT": {"encoding": "utf-8-sig"}}):
        _run()

    assert written["body"] == b"\xef\xbb\xbfcol\n1\n"


def test_the_temp_file_is_removed_after_the_upload(
    worker: dict[str, Any],
) -> None:
    """An uncapped export can be large; leaving it on the worker's disk would
    fill it up one export at a time."""
    paths: list[str] = []
    worker["storage"].upload_file.side_effect = lambda path, *_: paths.append(path)

    _run()

    assert len(paths) == 1
    assert not os.path.exists(paths[0])


def test_the_download_link_carries_the_name_and_type_to_serve_it_as(
    worker: dict[str, Any],
) -> None:
    _run()

    kwargs = worker["links"].create_download_link.call_args.kwargs
    assert kwargs["filename"] == "Sales_by_region.csv"
    assert kwargs["mimetype"].startswith("text/csv")
    assert kwargs["row_count"] == 3


def test_the_success_email_states_the_row_count(worker: dict[str, Any]) -> None:
    _run()

    worker["email"].send_export_email.assert_called_once()
    assert worker["email"].build_success_email.call_args.kwargs["row_count"] == 3


def test_a_user_without_an_email_still_gets_a_pollable_link(
    worker: dict[str, Any],
) -> None:
    worker["user"].email = None

    _run()

    worker["links"].create_download_link.assert_called_once()
    worker["email"].send_export_email.assert_not_called()


def test_a_failing_email_does_not_undo_a_finished_export(
    worker: dict[str, Any],
) -> None:
    """The file is uploaded and the link recorded; a send failure must not
    produce a misleading failure email or fail the task."""
    worker["email"].send_export_email.side_effect = RuntimeError("smtp down")

    _run()

    worker["links"].mark_export_failed.assert_not_called()


def test_the_export_is_recorded_in_the_audit_log_with_its_row_count(
    worker: dict[str, Any],
) -> None:
    _run()

    kwargs = worker["event_logger"].log_with_context.call_args.kwargs
    assert kwargs["action"] == "full_data_export"
    assert kwargs["status"] == "success"
    assert kwargs["row_count"] == 3
    assert kwargs["job_id"] == JOB_ID
    assert kwargs["export_kind"] == KIND_CHART
    assert kwargs["slice_id"] == 1
    # No request to read in a worker; asking for one would raise.
    assert kwargs["include_request_data"] is False


def test_a_failed_audit_write_does_not_fail_a_finished_export(
    worker: dict[str, Any],
) -> None:
    worker["event_logger"].log_with_context.side_effect = RuntimeError("db gone")

    _run()

    worker["links"].create_download_link.assert_called_once()


def test_access_is_rechecked_in_the_worker(worker: dict[str, Any]) -> None:
    """The job may have sat queued while the user's roles or the dataset's RLS
    changed."""
    _run()

    assert worker["command"].validated is True


def test_a_query_failure_is_reported_and_re_raised(
    worker: dict[str, Any],
) -> None:
    worker["command"].error = RuntimeError("the warehouse said no")

    with pytest.raises(RuntimeError):
        _run()

    worker["links"].create_download_link.assert_not_called()
    worker["links"].mark_export_failed.assert_called_once()
    worker["email"].build_failure_email.assert_called_once()
    assert worker["event_logger"].log_with_context.call_args.kwargs["status"] == "error"


def test_an_internal_error_is_not_quoted_back_to_the_requester(
    worker: dict[str, Any],
) -> None:
    worker["command"].error = RuntimeError("connection string: postgres://secret")

    with pytest.raises(RuntimeError):
        _run()

    assert worker["email"].build_failure_email.call_args.args[2] is None
    message = worker["links"].mark_export_failed.call_args.args[1]
    assert "postgres" not in message


def test_an_actionable_refusal_is_explained_to_the_requester(
    worker: dict[str, Any],
) -> None:
    """A query whose row cap cannot be removed is something the requester can
    do something about, so the reason is worth repeating back."""
    from superset.errors import ErrorLevel, SupersetError, SupersetErrorType

    worker["command"].error = SupersetErrorException(
        SupersetError(
            message="Its row limit cannot be removed.",
            error_type=SupersetErrorType.GENERIC_COMMAND_ERROR,
            level=ErrorLevel.ERROR,
        ),
        status=400,
    )

    with pytest.raises(SupersetErrorException):
        _run()

    assert (
        worker["email"].build_failure_email.call_args.args[2]
        == "Its row limit cannot be removed."
    )


def test_a_timeout_tells_the_requester_the_export_was_stopped(
    worker: dict[str, Any],
) -> None:
    worker["command"].error = SoftTimeLimitExceeded()

    with pytest.raises(SoftTimeLimitExceeded):
        _run()

    assert (
        worker["event_logger"].log_with_context.call_args.kwargs["status"] == "timeout"
    )
    message = worker["links"].mark_export_failed.call_args.args[1]
    assert "took too long" in message


def test_a_timed_out_export_cancels_its_warehouse_query(
    worker: dict[str, Any],
) -> None:
    """Closing the connection as the stack unwinds does not stop the query on
    every engine, so the export's own session has to be killed by name -- as
    the requester and inside a request context, without which a per-user OAuth2
    connection refuses the fresh connection the cancel is sent on."""
    worker["command"].error = SoftTimeLimitExceeded()

    with pytest.raises(SoftTimeLimitExceeded):
        _run()

    assert worker["command"].cancels == [
        {"user": worker["user"], "request_context": True}
    ]


def test_a_timeout_records_the_failure_before_it_cancels(
    worker: dict[str, Any],
) -> None:
    """Cancelling opens a fresh warehouse connection, and a connect that
    stalls past the minute left before the hard limit would leave the job
    reading "running" to its poller with no email sent."""
    order: list[str] = []
    worker["links"].mark_export_failed.side_effect = lambda *a, **k: order.append(
        "recorded"
    )
    worker["command"].on_cancel = lambda: order.append("cancelled")
    worker["command"].error = SoftTimeLimitExceeded()

    with pytest.raises(SoftTimeLimitExceeded):
        _run()

    assert order == ["recorded", "cancelled"]


def test_a_query_blocked_past_the_soft_limit_is_still_cancelled(
    worker: dict[str, Any], mocker: MockerFixture
) -> None:
    """Celery raises the soft limit from a signal handler, which only runs
    between bytecodes: a worker blocked inside the driver waiting on the
    warehouse never sees it, so a query that returns no rows before the hard
    limit would be killed with nothing asking the warehouse to stop. The
    cancel has to arrive from a thread the driver does not block."""
    command = worker["command"]
    released = threading.Event()
    command.on_cancel = released.set

    def blocked() -> Iterator[str]:
        # Stands in for a driver call that has not returned: no Python
        # bytecode of ours runs here for a signal handler to interleave with.
        assert released.wait(timeout=10), "the query was never cancelled"
        yield "a,b\n"

    command.stream_factory = blocked
    mocker.patch(f"{MODULE}._soft_time_limit", return_value=0.05)

    _run()

    assert command.cancels, "the blocked query was never cancelled"


def test_a_cancel_that_found_nothing_leaves_the_other_path_its_turn(
    worker: dict[str, Any],
) -> None:
    """The timer is armed when the job starts, so a warehouse that takes the
    whole limit to connect leaves it firing before there is any query to
    cancel. Treating that no-op as the one cancel would leave the statement
    submitted afterwards running until the hard limit killed the worker."""
    from superset.tasks.export_full_data import _cancel_export_query

    command = worker["command"]
    command.cancel_result = False
    done = threading.Event()
    app = current_app._get_current_object()  # noqa: SLF001

    _cancel_export_query(worker["source"], 7, app, done)
    assert not done.is_set()

    command.cancel_result = True
    _cancel_export_query(worker["source"], 7, app, done)
    assert done.is_set()

    # And once one landed, no further path cancels a query that is gone.
    _cancel_export_query(worker["source"], 7, app, done)
    assert len(command.cancels) == 2


def test_the_query_is_cancelled_once_however_many_paths_reach_it(
    worker: dict[str, Any], mocker: MockerFixture
) -> None:
    """The timer and the soft-limit handler both cancel; a session that is
    already gone must not be cancelled twice."""
    mocker.patch(f"{MODULE}._soft_time_limit", return_value=0)
    worker["command"].error = SoftTimeLimitExceeded()

    with pytest.raises(SoftTimeLimitExceeded):
        _run()

    assert len(worker["command"].cancels) == 1


def test_a_failure_landing_after_the_upload_keeps_the_download_link(
    worker: dict[str, Any],
) -> None:
    """A soft time limit is raised asynchronously, so it can land after the
    file was uploaded and its link recorded. The file is downloadable by then;
    replacing its record with a failure would strand it."""
    from datetime import datetime, timezone

    from superset.tasks.export_full_data import _handle_failure

    worker["links"].get_export_status.return_value = {"status": STATUS_READY}

    _handle_failure(
        job_id=JOB_ID,
        user_email=worker["user"].email,
        label="Sales by region",
        requested_at=datetime.now(tz=timezone.utc),
        message="stopped",
        reason=None,
    )

    worker["links"].mark_export_failed.assert_not_called()
    worker["email"].send_export_email.assert_not_called()


def test_an_export_queued_for_a_deleted_user_does_not_run(
    worker: dict[str, Any], mocker: MockerFixture
) -> None:
    """Running the query as nobody would run it unfiltered."""
    mocker.patch(f"{MODULE}.security_manager.get_user_by_id", return_value=None)

    with pytest.raises(Exception, match="no longer exists"):
        _run()

    worker["storage"].upload_file.assert_not_called()


def test_an_export_queued_before_storage_was_cleared_fails_clearly(
    worker: dict[str, Any],
) -> None:
    with patch.dict(current_app.config, {"EXPORT_STORAGE": {}}):
        with pytest.raises(Exception, match="EXPORT_STORAGE"):
            _run()

    worker["links"].mark_export_failed.assert_called_once()


@pytest.mark.parametrize("fails", [False, True])
def test_the_in_flight_lock_is_released_either_way(
    worker: dict[str, Any], fails: bool
) -> None:
    """A lock left behind would refuse the user's next export until its TTL."""
    if fails:
        worker["command"].error = RuntimeError("boom")
        with pytest.raises(RuntimeError):
            _run()
    else:
        _run()

    worker["release"].assert_called_once_with(LOCK_PARAMS, LOCK_TOKEN)


def test_pollers_learn_the_worker_started_before_it_finishes(
    worker: dict[str, Any],
) -> None:
    """Queue delay would otherwise eat the client's wait window."""
    _run()

    worker["links"].mark_export_running.assert_called_once()
    assert worker["links"].mark_export_running.call_args.args[0] == uuid.UUID(JOB_ID)


def test_a_partial_note_reaches_the_success_email(worker: dict[str, Any]) -> None:
    """A chart with more than one query exports its main result set only, and
    the email has to say so."""
    _run({"label": "Sales by region", "partial_note": "main result set only"})

    assert (
        worker["email"].build_success_email.call_args.kwargs["partial_note"]
        == "main result set only"
    )


def test_the_requesters_address_survives_the_export(worker: dict[str, Any]) -> None:
    """The export's own session commits and closes part-way through, which
    detaches the user resolved at the start; reading the address afterwards
    would raise and nobody would be emailed at all."""
    user = worker["user"]
    captured: list[str] = []
    worker["email"].send_export_email.side_effect = lambda to, *_: captured.append(to)

    def detach_on_write(local_path: str, bucket: str, key: str) -> None:
        # Stand-in for the commit inside the stream: touching the instance
        # afterwards raises, the way a detached-and-expired one does.
        type(user).email = property(
            lambda self: (_ for _ in ()).throw(RuntimeError("detached"))
        )

    worker["storage"].upload_file.side_effect = detach_on_write
    try:
        _run()
    finally:
        del type(user).email

    assert captured == ["analyst@example.com"]


def test_a_failed_export_is_logged_against_the_user_who_asked(
    worker: dict[str, Any], mocker: MockerFixture
) -> None:
    """The handlers run after override_user has exited, and the event logger
    reads the user from flask.g, so the acting user has to be established
    again or every failure is attributed to nobody."""
    acting: list[Any] = []
    real_override = __import__(
        "superset.utils.core", fromlist=["override_user"]
    ).override_user

    def record(user: Any, force: bool = True) -> Any:
        acting.append(user)
        return real_override(user, force)

    mocker.patch(f"{MODULE}.override_user", side_effect=record)
    worker["command"].error = RuntimeError("boom")

    with pytest.raises(RuntimeError):
        _run()

    # Once for the export, once around the audit of its failure.
    assert len(acting) == 2
    assert acting[1] is worker["user"]


class _DetachedUser:
    """A user instance whose session has been closed under it, as the one
    resolved at the start of the task has been by the time the file is done."""

    email = "analyst@example.com"

    @property
    def id(self) -> int:
        raise RuntimeError("Instance is not bound to a Session")


def test_a_successful_export_is_logged_against_the_user_who_asked(
    worker: dict[str, Any], mocker: MockerFixture
) -> None:
    """The export's own session commits and closes part-way through, which
    expires the user resolved at the start. The event logger reads the user
    from flask.g and swallows the failure, and its fallback needs a request
    context a worker does not have -- so the one row carrying the row count
    would carry no "who"."""
    from superset.utils.core import get_user_id

    live = SimpleNamespace(id=7, email="analyst@example.com")
    mocker.patch(
        f"{MODULE}.security_manager.get_user_by_id",
        side_effect=[_DetachedUser(), live],
    )
    seen: list[int | None] = []
    worker["event_logger"].log_with_context.side_effect = lambda *a, **k: seen.append(
        get_user_id()
    )

    _run()

    assert seen == [7]


def test_the_export_runs_inside_a_request_context(
    worker: dict[str, Any], mocker: MockerFixture
) -> None:
    """A worker has no originating request, and one is needed to build the
    OAuth2 redirect URI: without it a per-user OAuth2 connection falls back to
    the connection's stored credential rather than the requester's token."""
    from flask import has_request_context

    seen: list[bool] = []
    source = worker["source"]

    def resolve(*args: Any, **kwargs: Any) -> Any:
        seen.append(has_request_context())
        return source

    mocker.patch(f"{MODULE}.resolve_source", side_effect=resolve)

    _run()

    assert seen == [True]


def test_a_query_the_timer_cancelled_is_reported_as_a_timeout(
    worker: dict[str, Any], mocker: MockerFixture
) -> None:
    """The timer's cancel usually makes the driver raise before Celery's signal
    arrives, and the warehouse reports that as an error of its own. Reported as
    what it is: the export ran out of time."""
    command = worker["command"]
    released = threading.Event()
    command.on_cancel = released.set

    def cancelled_by_the_timer() -> Iterator[str]:
        assert released.wait(timeout=10), "the query was never cancelled"
        raise RuntimeError("canceling statement due to user request")
        yield ""  # pragma: no cover

    command.stream_factory = cancelled_by_the_timer
    mocker.patch(f"{MODULE}._soft_time_limit", return_value=0.05)

    with pytest.raises(RuntimeError):
        _run()

    assert (
        worker["event_logger"].log_with_context.call_args.kwargs["status"] == "timeout"
    )
    assert "took too long" in worker["links"].mark_export_failed.call_args.args[1]


def test_a_failure_before_the_soft_limit_is_still_an_error(
    worker: dict[str, Any],
) -> None:
    """The timeout flag must not turn every late failure into a timeout: a
    query that failed on its own is still the requester's to act on."""
    worker["command"].error = RuntimeError('relation "sales" does not exist')

    with pytest.raises(RuntimeError):
        _run()

    kwargs = worker["event_logger"].log_with_context.call_args.kwargs
    assert kwargs["status"] == "error"
    assert kwargs["error_type"] == "RuntimeError"


def test_an_export_past_the_size_ceiling_is_stopped_and_explained(
    worker: dict[str, Any],
) -> None:
    """``FULL_DATA_EXPORT_MAX_BYTES`` bounds the worker's local disk, so it is
    checked as the file is written rather than once it is on disk."""
    with patch.dict(current_app.config, {"FULL_DATA_EXPORT_MAX_BYTES": 4}):
        with pytest.raises(SupersetErrorException) as caught:
            _run()

    assert "4 Bytes" in str(caught.value.error.message)


def test_the_size_ceiling_reaches_the_requester_and_uploads_nothing(
    worker: dict[str, Any],
) -> None:
    """A size the requester can work with, not a generic failure -- and no
    partial file, which is the whole point of stopping rather than truncating."""
    with patch.dict(current_app.config, {"FULL_DATA_EXPORT_MAX_BYTES": 4}):
        with pytest.raises(SupersetErrorException):
            _run()

    assert "grew past" in worker["email"].build_failure_email.call_args.args[2]
    worker["storage"].upload_file.assert_not_called()


def test_no_size_ceiling_is_the_default(worker: dict[str, Any]) -> None:
    """Removing the row cap is the point of the feature, so the ceiling is an
    operator setting rather than a default."""
    assert current_app.config["FULL_DATA_EXPORT_MAX_BYTES"] is None

    _run()

    worker["storage"].upload_file.assert_called_once()
