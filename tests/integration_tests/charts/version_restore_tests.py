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
"""Integration tests for chart (Slice) version restore.

Covers POST /api/v1/chart/<uuid>/versions/<version_uuid>/restore: the
non-destructive revert applies the target snapshot, appends a new
version row, attributes the change to the restoring user, and returns
the documented 400/404 errors for malformed or unknown UUIDs.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
from unittest.mock import patch
from uuid import UUID

import pytest
import sqlalchemy as sa
from sqlalchemy_continuum import version_class

from superset import security_manager
from superset.commands.chart.restore_version import RestoreChartVersionCommand
from superset.connectors.sqla.models import SqlaTable
from superset.extensions import db
from superset.models.slice import Slice
from superset.utils import json as _json
from tests.integration_tests.base_tests import SupersetTestCase
from tests.integration_tests.constants import ADMIN_USERNAME
from tests.integration_tests.fixtures.birth_names_dashboard import (  # noqa: F401
    load_birth_names_dashboard_with_slices,
    load_birth_names_data,
)


def _get_version_rows(chart: Slice) -> list[Any]:
    ver_cls = version_class(Slice)
    return (
        db.session.query(ver_cls)
        .filter(ver_cls.id == chart.id, ver_cls.uuid == chart.uuid)
        .order_by(ver_cls.transaction_id.asc())
        .all()
    )


def _persist_fixture_state() -> None:
    """Force fixture's pending INSERTs to commit in their own transaction.

    The birth_names fixture stages charts and the dashboard via session.add()
    but does not commit. Without this, the test's first commit batches the
    INSERTs and UPDATEs into the same Continuum transaction, causing the
    existing version row to be updated in place instead of a new one being
    created.
    """
    db.session.commit()


class TestChartRestoreApi(SupersetTestCase):
    """T037 — POST /api/v1/chart/<uuid>/versions/<version_uuid>/restore."""

    @pytest.fixture(autouse=True)
    def _load_data(self, load_birth_names_dashboard_with_slices):  # noqa: PT004, F811
        pass

    def _restore(self, chart_uuid: str, version_uuid: str) -> Any:
        return self.client.post(
            f"/api/v1/chart/{chart_uuid}/versions/{version_uuid}/restore"
        )

    def _list(self, chart_uuid: str) -> Any:
        return self.client.get(f"/api/v1/chart/{chart_uuid}/versions/")

    def test_restore_applies_scalar_field_from_target_version(self) -> None:
        """Restoring version 0 puts the slice_name back to its pre-edit value
        and appends a new version entry."""
        _persist_fixture_state()
        chart: Slice = (
            db.session.query(Slice).filter(Slice.slice_name == "Girls").first()
        )
        assert chart is not None
        chart_uuid = str(chart.uuid)
        original_name = chart.slice_name

        # Produce two additional saves so version history is 0/1/2.
        chart.slice_name = "Girls v1"
        db.session.commit()
        chart.slice_name = "Girls v2"
        db.session.commit()

        self.login(ADMIN_USERNAME)
        rv_list = self._list(chart_uuid)
        assert rv_list.status_code == 200
        listing = _json.loads(rv_list.data.decode("utf-8"))
        initial_count = listing["count"]
        assert initial_count >= 3
        target_uuid = listing["result"][0]["version_uuid"]

        # Restore to the first version (the original "Girls" name).
        rv = self._restore(chart_uuid, target_uuid)
        assert rv.status_code == 200, rv.data

        # Live state matches the restored snapshot.
        db.session.expire_all()
        chart = db.session.query(Slice).filter(Slice.uuid == chart.uuid).one()
        assert chart.slice_name == original_name

        # A new version row was recorded (non-destructive).
        rv_list2 = self._list(chart_uuid)
        body = _json.loads(rv_list2.data.decode("utf-8"))
        assert body["count"] == initial_count + 1

        # Cleanup
        chart.slice_name = original_name
        db.session.commit()

    def test_restore_refuses_externally_managed_chart(self) -> None:
        """Restore is withheld server-side from an externally
        managed chart even for an admin who could otherwise edit it — the
        endpoint returns 403, not 200, so a direct API call cannot bypass the
        browser gate.

        Chart is the representative real-model/real-endpoint case; the guard
        lives in the shared BaseRestoreVersionCommand.validate(), so the
        dashboard and dataset commands inherit it (pinned across all three by
        the parametrized unit test in
        tests/unit_tests/commands/test_base_restore_version_command.py)."""
        _persist_fixture_state()
        chart: Slice = (
            db.session.query(Slice).filter(Slice.slice_name == "Boys").first()
        )
        assert chart is not None
        chart_uuid = str(chart.uuid)

        # A save so there is a prior version to target.
        chart.slice_name = "Boys v1"
        db.session.commit()

        self.login(ADMIN_USERNAME)
        listing = _json.loads(self._list(chart_uuid).data.decode("utf-8"))
        target_uuid = listing["result"][-1]["version_uuid"]

        # Mark the chart as externally managed, then attempt the restore.
        chart.is_managed_externally = True
        db.session.commit()
        try:
            rv = self._restore(chart_uuid, target_uuid)
            assert rv.status_code == 403, rv.data
            # The refusal did not mutate the chart.
            db.session.expire_all()
            chart = db.session.query(Slice).filter(Slice.uuid == chart.uuid).one()
            assert chart.slice_name == "Boys v1"
        finally:
            # Cleanup
            chart.is_managed_externally = False
            chart.slice_name = "Boys"
            db.session.commit()

    def test_restore_fully_overwrites_a_concurrently_committed_edit(self) -> None:
        """End-to-end, a restore fully overwrites an edit committed
        by another connection — the concurrent value does not survive.

        The dialect-independent regression guard for the fix is the unit test
        (``test_restore_version_concurrency.py``) asserting the locking re-read
        chain — ``query(...).populate_existing().enable_eagerloads(False)
        .filter_by(id=…, uuid=…, deleted_at=None).with_for_update()
        .one_or_none()`` — so dropping the lock, the reload, or a pinned
        predicate fails there on every backend. (There is deliberately no
        ``refresh()``: a bare refresh returns the transaction's first-read
        snapshot under REPEATABLE READ.) This test exercises the real command
        + DB through that locking path and asserts the correct end state. It
        reproduces the MySQL/InnoDB REPEATABLE-READ staleness *only* when the
        restore shares this session's pre-edit read view (no commit between
        the load below and the ``@transaction`` restore); where that holds,
        the pre-fix (plain-refresh) code leaves the concurrent edit in place
        and this assertion fails. It is not relied on as the sole MySQL guard
        for that reason.
        """
        _persist_fixture_state()
        chart: Slice = (
            db.session.query(Slice).filter(Slice.slice_name == "Boys").first()
        )
        assert chart is not None
        chart_id = chart.id
        chart_uuid = chart.uuid
        assert chart_uuid is not None

        # Edit + commit so there is a version whose value equals the *current*
        # live value — that version is the restore target.
        chart.slice_name = "Boys v1"
        db.session.commit()

        self.login(ADMIN_USERNAME)
        listing = _json.loads(self._list(str(chart_uuid)).data.decode("utf-8"))
        target = listing["result"][-1]  # the latest version == "Boys v1"
        target_uuid = UUID(target["version_uuid"])

        # Load the chart into THIS session (establishing its read snapshot /
        # identity map) BEFORE the concurrent edit; then commit an edit from a
        # SEPARATE connection. This is the interleaving a non-locking refresh
        # would miss.
        loaded = db.session.query(Slice).filter(Slice.id == chart_id).one()
        assert loaded.slice_name == "Boys v1"  # loaded == restore target
        with db.engine.begin() as conn:
            conn.execute(
                sa.text("UPDATE slices SET slice_name = :n WHERE id = :i"),
                {"n": "edited by another connection", "i": chart_id},
            )

        try:
            RestoreChartVersionCommand(chart_uuid, target_uuid).run()

            db.session.expire_all()
            live = db.session.query(Slice).filter(Slice.id == chart_id).one()
            assert live.slice_name == "Boys v1", (
                "restore did not fully overwrite the concurrent edit: "
                f"{live.slice_name!r}"
            )
        finally:
            # Cleanup runs even if the restore raises or the assertion fails, so
            # the shared fixture chart never leaks a foreign name into later
            # tests.
            db.session.rollback()
            with db.engine.begin() as conn:
                conn.execute(
                    sa.text("UPDATE slices SET slice_name = :n WHERE id = :i"),
                    {"n": "Boys", "i": chart_id},
                )

    def test_restore_raises_not_found_when_hard_deleted_before_lock(self) -> None:
        """A concurrent hard delete committed between validate()'s
        unlocked read and the FOR UPDATE lock must surface as the documented
        404 (``not_found_exc``), not the transaction wrapper's generic 422.

        The race is injected deterministically: ``validate`` is patched to
        return the live entity and, as its side effect, commit the delete from
        a separate connection — exactly the window the locking re-read closes.
        The pre-fix code (bare ``refresh()``) raised ``InvalidRequestError``
        here, which ``on_error`` wrapped into ``failed_exc`` (422).
        """
        _persist_fixture_state()
        chart: Slice = (
            db.session.query(Slice).filter(Slice.slice_name == "Boys").first()
        )
        assert chart is not None
        chart_id = chart.id
        chart_uuid = chart.uuid
        assert chart_uuid is not None

        chart.slice_name = "Boys v1"
        db.session.commit()
        self.login(ADMIN_USERNAME)
        listing = _json.loads(self._list(str(chart_uuid)).data.decode("utf-8"))
        target_uuid = UUID(listing["result"][-1]["version_uuid"])
        loaded = db.session.query(Slice).filter(Slice.id == chart_id).one()

        def _hard_delete_then_return() -> Slice:
            # Separate connection/transaction — a genuine second session. Drop
            # the M2M attachment rows first to satisfy the dashboard_slices FK,
            # then the live row.
            with db.engine.begin() as conn:
                conn.execute(
                    sa.text("DELETE FROM dashboard_slices WHERE slice_id = :i"),
                    {"i": chart_id},
                )
                conn.execute(
                    sa.text("DELETE FROM slices WHERE id = :i"), {"i": chart_id}
                )
            return loaded

        cmd = RestoreChartVersionCommand(chart_uuid, target_uuid)
        with patch.object(cmd, "validate", side_effect=_hard_delete_then_return):
            with pytest.raises(cmd.not_found_exc):
                cmd.run()

    def test_restore_refuses_when_soft_deleted_before_lock(self) -> None:
        """A concurrent soft delete (``deleted_at`` set) committed
        between validate() and the lock must refuse — not silently resurrect
        the archived entity and report success.

        Column loads (``get()``/``refresh()``) bypass the global active-row
        filter, so the fix's explicit ``deleted_at IS NULL`` predicate on the
        locking query is what makes the soft-deleted row read as absent
        (``one_or_none()`` → None → ``not_found_exc``). Without it the revert
        would run against the archived row.
        """
        _persist_fixture_state()
        chart: Slice = (
            db.session.query(Slice).filter(Slice.slice_name == "Boys").first()
        )
        assert chart is not None
        chart_id = chart.id
        chart_uuid = chart.uuid
        assert chart_uuid is not None

        chart.slice_name = "Boys v1"
        db.session.commit()
        self.login(ADMIN_USERNAME)
        listing = _json.loads(self._list(str(chart_uuid)).data.decode("utf-8"))
        target_uuid = UUID(listing["result"][-1]["version_uuid"])
        loaded = db.session.query(Slice).filter(Slice.id == chart_id).one()

        def _soft_delete_then_return() -> Slice:
            with db.engine.begin() as conn:
                conn.execute(
                    sa.text("UPDATE slices SET deleted_at = :ts WHERE id = :i"),
                    {"ts": datetime.now(timezone.utc), "i": chart_id},
                )
            return loaded

        cmd = RestoreChartVersionCommand(chart_uuid, target_uuid)
        try:
            with patch.object(cmd, "validate", side_effect=_soft_delete_then_return):
                with pytest.raises(cmd.not_found_exc):
                    cmd.run()
        finally:
            # Cleanup — clear the archival flag so a shared/session-scoped row
            # does not leak a soft-deleted state into later tests. Unconditional:
            # if run() raises anything other than not_found_exc, pytest.raises
            # propagates it, and a trailing cleanup would never execute.
            db.session.rollback()
            with db.engine.begin() as conn:
                conn.execute(
                    sa.text("UPDATE slices SET deleted_at = NULL WHERE id = :i"),
                    {"i": chart_id},
                )

    def test_restore_returns_404_for_unknown_uuid(self) -> None:
        self.login(ADMIN_USERNAME)
        rv = self._restore(
            "00000000-0000-0000-0000-000000000000",
            "00000000-0000-0000-0000-000000000001",
        )
        assert rv.status_code == 404

    def test_restore_returns_404_for_unknown_version_uuid(self) -> None:
        _persist_fixture_state()
        chart: Slice = (
            db.session.query(Slice).filter(Slice.slice_name == "Boys").first()
        )
        assert chart is not None
        self.login(ADMIN_USERNAME)
        rv = self._restore(str(chart.uuid), "00000000-0000-0000-0000-000000000099")
        assert rv.status_code == 404

    def test_restore_returns_400_for_invalid_entity_uuid(self) -> None:
        self.login(ADMIN_USERNAME)
        rv = self._restore("not-a-uuid", "00000000-0000-0000-0000-000000000001")
        assert rv.status_code == 400

    def test_restore_returns_400_for_invalid_version_uuid(self) -> None:
        _persist_fixture_state()
        chart: Slice = (
            db.session.query(Slice).filter(Slice.slice_name == "Boys").first()
        )
        assert chart is not None
        self.login(ADMIN_USERNAME)
        rv = self._restore(str(chart.uuid), "not-a-uuid")
        assert rv.status_code == 400

    def test_get_version_returns_historical_snapshot(self) -> None:
        """GET /versions/<uuid>/ returns the chart's fields at that version
        without modifying live state."""
        _persist_fixture_state()
        chart: Slice = (
            db.session.query(Slice).filter(Slice.slice_name == "Girls").first()
        )
        assert chart is not None
        chart_uuid = str(chart.uuid)
        original_name = chart.slice_name

        chart.slice_name = "Girls (v1)"
        db.session.commit()

        self.login(ADMIN_USERNAME)
        listing = _json.loads(self._list(chart_uuid).data.decode("utf-8"))
        assert listing["count"] >= 2
        # The earliest entry should still hold the original slice_name.
        first_version_uuid = listing["result"][0]["version_uuid"]

        rv = self.client.get(
            f"/api/v1/chart/{chart_uuid}/versions/{first_version_uuid}/"
        )
        assert rv.status_code == 200, rv.data
        body = _json.loads(rv.data.decode("utf-8"))["result"]
        assert body["slice_name"] == original_name
        assert body["_version"]["version_uuid"] == first_version_uuid
        assert body["_version"]["version_number"] == 0
        # Live row unchanged.
        db.session.expire_all()
        live = db.session.query(Slice).filter(Slice.uuid == chart.uuid).one()
        assert live.slice_name == "Girls (v1)"

        # Cleanup
        live.slice_name = original_name
        db.session.commit()

    def test_get_version_returns_404_for_unknown_entity(self) -> None:
        self.login(ADMIN_USERNAME)
        rv = self.client.get(
            "/api/v1/chart/00000000-0000-0000-0000-000000000000"
            "/versions/00000000-0000-0000-0000-000000000001/"
        )
        assert rv.status_code == 404

    def test_get_version_returns_400_for_invalid_uuid(self) -> None:
        self.login(ADMIN_USERNAME)
        rv = self.client.get(
            "/api/v1/chart/not-a-uuid/versions/00000000-0000-0000-0000-000000000001/"
        )
        assert rv.status_code == 400

    def test_restore_stamps_changed_by_with_restoring_user(self) -> None:
        """After a restore, changed_by_fk on the live entity must point at
        the restoring user (not at whoever authored the version being
        restored). created_by_fk stays unchanged. The new version row
        produced by the restore also carries the restoring user in its
        changed_by metadata.
        """
        from superset.daos.version import derive_version_uuid

        _persist_fixture_state()
        self.login(ADMIN_USERNAME)
        admin_id = self.get_user(ADMIN_USERNAME).id
        chart: Slice = (
            db.session.query(Slice).filter(Slice.slice_name == "Girls").first()
        )
        assert chart is not None
        chart_id = chart.id
        chart_uuid = str(chart.uuid)
        entity_uuid = chart.uuid
        assert entity_uuid is not None
        original_name = chart.slice_name
        original_created_by = chart.created_by_fk
        before_changed_on = chart.changed_on

        # Produce a second version to restore to.
        chart.slice_name = "Girls v1"
        db.session.commit()

        ver_cls = version_class(Slice)
        first_tx = (
            db.session.query(ver_cls.transaction_id)
            .filter(ver_cls.id == chart_id, ver_cls.uuid == entity_uuid)
            .order_by(ver_cls.transaction_id.asc())
            .limit(1)
            .scalar()
        )
        assert first_tx is not None
        target_uuid = str(derive_version_uuid(entity_uuid, first_tx))

        rv = self.client.post(
            f"/api/v1/chart/{chart_uuid}/versions/{target_uuid}/restore"
        )
        assert rv.status_code == 200, rv.data

        db.session.expire_all()
        chart = db.session.query(Slice).filter(Slice.id == chart_id).one()

        # Live entity checks.
        assert chart.slice_name == original_name
        assert chart.created_by_fk == original_created_by
        assert chart.changed_by_fk == admin_id, (
            f"Expected changed_by_fk to be restoring user id={admin_id}, "
            f"got {chart.changed_by_fk}"
        )
        if before_changed_on is not None and chart.changed_on is not None:
            assert chart.changed_on >= before_changed_on

        # The new version row produced by the restore must attribute the
        # change to the restoring user.
        rv_list = self.client.get(f"/api/v1/chart/{chart_uuid}/versions/")
        assert rv_list.status_code == 200
        body = _json.loads(rv_list.data.decode("utf-8"))
        latest_entry = body["result"][-1]
        assert latest_entry["changed_by"] is not None, (
            "New version row should have a changed_by"
        )
        assert latest_entry["changed_by"]["id"] == admin_id

        # Cleanup
        chart.slice_name = original_name
        db.session.commit()

    def test_activity_etag_round_trips_as_restore_if_match(self) -> None:
        """The history panel's contract, end to end: the ``ETag`` on the
        activity read is accepted as ``If-Match`` by the restore while the
        chart is unchanged, and refused with 412 once a save lands after the
        read, without touching the live row."""
        _persist_fixture_state()
        self.login(ADMIN_USERNAME)
        chart: Slice = (
            db.session.query(Slice).filter(Slice.slice_name == "Girls").first()
        )
        assert chart is not None
        chart_id = chart.id
        chart_uuid = str(chart.uuid)
        original_name = chart.slice_name

        try:
            chart.slice_name = "Girls v1"
            db.session.commit()
            chart.slice_name = "Girls v2"
            db.session.commit()

            def read_history() -> tuple[str, str]:
                rv_activity = self.client.get(
                    f"/api/v1/chart/{chart_uuid}/activity/",
                    query_string={"include": "self", "page_size": 1},
                )
                assert rv_activity.status_code == 200, rv_activity.data
                etag = rv_activity.headers.get("ETag")
                assert etag, "activity response carries no ETag"
                rv_list = self.client.get(f"/api/v1/chart/{chart_uuid}/versions/")
                listing = _json.loads(rv_list.data.decode("utf-8"))
                return etag, listing["result"][0]["version_uuid"]

            # Unchanged since the read: the restore goes through.
            etag, first_version = read_history()
            rv = self.client.post(
                f"/api/v1/chart/{chart_uuid}/versions/{first_version}/restore",
                headers={"If-Match": etag},
            )
            assert rv.status_code == 200, rv.data

            # A save lands after the read: the restore is refused.
            etag, first_version = read_history()
            db.session.expire_all()
            chart = db.session.query(Slice).filter(Slice.id == chart_id).one()
            chart.slice_name = "Girls v3"
            db.session.commit()

            rv = self.client.post(
                f"/api/v1/chart/{chart_uuid}/versions/{first_version}/restore",
                headers={"If-Match": etag},
            )
            assert rv.status_code == 412, rv.data
            db.session.expire_all()
            chart = db.session.query(Slice).filter(Slice.id == chart_id).one()
            assert chart.slice_name == "Girls v3"
        finally:
            db.session.rollback()
            chart = db.session.query(Slice).filter(Slice.id == chart_id).one()
            chart.slice_name = original_name
            db.session.commit()

    def test_put_response_returns_old_and_new_version_numbers(self) -> None:
        """PUT /api/v1/chart/<id> response must include old_version and
        new_version matching the list-versions ordering."""
        _persist_fixture_state()
        chart: Slice = (
            db.session.query(Slice).filter(Slice.slice_name == "Girls").first()
        )
        assert chart is not None
        chart_id = chart.id
        original_name = chart.slice_name

        ver_cls = version_class(Slice)
        # Pin to (id, uuid), as the API's version lookup does. A shared test
        # database recycles integer ids across the suite, so an id-only count
        # picks up shadow rows belonging to hard-deleted predecessors and
        # over-states this chart's history.
        count_before = (
            db.session.query(ver_cls)
            .filter(ver_cls.id == chart_id, ver_cls.uuid == chart.uuid)
            .count()
        )
        expected_old = count_before - 1 if count_before > 0 else None

        self.login(ADMIN_USERNAME)
        rv = self.client.put(
            f"/api/v1/chart/{chart_id}",
            json={"slice_name": "put-response-version-test"},
        )
        assert rv.status_code == 200, rv.data
        body = _json.loads(rv.data.decode("utf-8"))
        assert body["id"] == chart_id
        assert body["old_version"] == expected_old
        assert body["new_version"] is not None
        assert "old_transaction_id" in body
        assert "new_transaction_id" in body
        if body["old_transaction_id"] is not None:
            assert body["new_transaction_id"] != body["old_transaction_id"]

        # Cleanup
        chart = db.session.query(Slice).filter(Slice.id == chart_id).one()
        chart.slice_name = original_name
        db.session.commit()

    def test_restore_denies_non_editor_with_write_permission(self) -> None:
        """A user holding can_write on Chart but who is not an editor of
        THIS chart gets 403 from the command's ``raise_for_editorship``
        branch — the interesting case route-level ``@protect()`` cannot
        catch."""
        from superset.daos.version import derive_version_uuid
        from tests.integration_tests.constants import ALPHA_USERNAME

        _persist_fixture_state()
        chart: Slice = (
            db.session.query(Slice).filter(Slice.slice_name == "Girls").first()
        )
        assert chart is not None
        # Ensure alpha is not an editor of the fixture chart.
        alpha = self.get_user(ALPHA_USERNAME)
        assert alpha not in chart.editors

        ver_cls = version_class(Slice)
        entity_uuid = chart.uuid
        assert entity_uuid is not None
        first_tx = (
            db.session.query(ver_cls.transaction_id)
            .filter(ver_cls.id == chart.id, ver_cls.uuid == chart.uuid)
            .order_by(ver_cls.transaction_id.asc())
            .limit(1)
            .scalar()
        )
        assert first_tx is not None
        target_uuid = str(derive_version_uuid(entity_uuid, first_tx))

        self.login(ALPHA_USERNAME)
        rv = self._restore(str(chart.uuid), target_uuid)
        assert rv.status_code == 403, rv.data
        db.session.refresh(chart)
        assert chart.slice_name == "Girls"

    def test_restore_returns_404_when_capture_disabled(self) -> None:
        """With ENABLE_VERSIONING_CAPTURE off, the restore route is inert:
        Continuum's write listeners are detached, so a revert would mutate
        the live entity with no new version row — a destructive, untracked
        write. The command refuses with 404 before touching anything."""
        _persist_fixture_state()
        chart: Slice = (
            db.session.query(Slice).filter(Slice.slice_name == "Girls").first()
        )
        assert chart is not None
        original_name = chart.slice_name

        self.login(ADMIN_USERNAME)
        listing = _json.loads(self._list(str(chart.uuid)).data.decode("utf-8"))
        target_uuid = listing["result"][0]["version_uuid"]

        self.app.config["ENABLE_VERSIONING_CAPTURE"] = False
        try:
            rv = self._restore(str(chart.uuid), target_uuid)
        finally:
            self.app.config["ENABLE_VERSIONING_CAPTURE"] = True
        assert rv.status_code == 404, rv.data

        db.session.expire_all()
        live = db.session.query(Slice).filter(Slice.id == chart.id).one()
        assert live.slice_name == original_name

    def test_restore_returns_404_for_other_entitys_version_uuid(self) -> None:
        """A version_uuid belonging to a DIFFERENT chart must not resolve:
        version identity is (entity_uuid, transaction), so entity A's
        version_uuid presented under entity B's path is a 404."""
        from superset.daos.version import derive_version_uuid

        _persist_fixture_state()
        girls: Slice = (
            db.session.query(Slice).filter(Slice.slice_name == "Girls").first()
        )
        boys: Slice = db.session.query(Slice).filter(Slice.slice_name == "Boys").first()
        assert girls is not None
        assert boys is not None

        ver_cls = version_class(Slice)
        boys_uuid = boys.uuid
        assert boys_uuid is not None
        boys_tx = (
            db.session.query(ver_cls.transaction_id)
            .filter(ver_cls.id == boys.id, ver_cls.uuid == boys_uuid)
            .order_by(ver_cls.transaction_id.asc())
            .limit(1)
            .scalar()
        )
        assert boys_tx is not None
        boys_version_uuid = str(derive_version_uuid(boys_uuid, boys_tx))

        self.login(ADMIN_USERNAME)
        rv = self._restore(str(girls.uuid), boys_version_uuid)
        assert rv.status_code == 404, rv.data

    def test_restore_stamps_action_kind_restore_on_transaction(self) -> None:
        """The restoring commit's version_transaction row must carry
        ``action_kind='restore'`` so the activity feed renders it as a
        restore, not an ordinary save (contract in versioning/changes)."""
        from sqlalchemy_continuum import versioning_manager

        from superset.daos.version import derive_version_uuid

        _persist_fixture_state()
        chart: Slice = (
            db.session.query(Slice).filter(Slice.slice_name == "Girls").first()
        )
        assert chart is not None
        chart_id = chart.id
        original_name = chart.slice_name

        chart.slice_name = "Girls action-kind v1"
        db.session.commit()

        ver_cls = version_class(Slice)
        entity_uuid = chart.uuid
        assert entity_uuid is not None
        first_tx = (
            db.session.query(ver_cls.transaction_id)
            .filter(ver_cls.id == chart_id, ver_cls.uuid == entity_uuid)
            .order_by(ver_cls.transaction_id.asc())
            .limit(1)
            .scalar()
        )
        target_uuid = str(derive_version_uuid(entity_uuid, first_tx))

        self.login(ADMIN_USERNAME)
        rv = self._restore(str(chart.uuid), target_uuid)
        assert rv.status_code == 200, rv.data

        latest_tx = (
            db.session.query(ver_cls.transaction_id)
            .filter(ver_cls.id == chart_id, ver_cls.uuid == entity_uuid)
            .order_by(ver_cls.transaction_id.desc())
            .limit(1)
            .scalar()
        )
        tx_tbl = versioning_manager.transaction_cls.__table__
        action_kind = (
            db.session.execute(tx_tbl.select().where(tx_tbl.c.id == latest_tx))
            .mappings()
            .one()["action_kind"]
        )
        assert action_kind == "restore"

        # Cleanup
        db.session.expire_all()
        chart = db.session.query(Slice).filter(Slice.id == chart_id).one()
        chart.slice_name = original_name
        db.session.commit()


class TestChartRestoreDataAccess(SupersetTestCase):
    """Restore re-runs the datasource-access check on the content being
    restored, consistent with the create/update path.

    An editor of a chart whose stored datasource the editor currently cannot
    reach must be refused the restore, exactly as the update PUT of that same
    binding is refused. Granting the editor access lets the restore proceed.
    """

    PROBE = "restore_access_probe_chart"
    ROLE = "restore_chart_dataaccess_editor"
    SOURCE_PREFIX = "restore_access_probe_src_"
    SAVED_QUERY_LABEL = "restore_access_probe_saved_query"

    @pytest.fixture(autouse=True)
    def _load_data(self, load_birth_names_dashboard_with_slices):  # noqa: PT004, F811
        pass

    def tearDown(self) -> None:  # noqa: N802
        self._drop_probe_and_role()
        super().tearDown()

    def _drop_probe_and_role(self) -> None:
        from superset.models.helpers import skip_visibility_filter
        from superset.models.sql_lab import SavedQuery

        db.session.rollback()
        for chart in db.session.query(Slice).filter_by(slice_name=self.PROBE).all():
            chart.editors = []
            db.session.delete(chart)
        db.session.commit()
        # Probe data sources may be soft-deleted by a test, so read them past
        # the visibility filter to clean them up.
        with skip_visibility_filter(db.session, SqlaTable):
            probe_sources = (
                db.session.query(SqlaTable)
                .filter(SqlaTable.table_name.like(f"{self.SOURCE_PREFIX}%"))
                .all()
            )
        for source in probe_sources:
            db.session.delete(source)
        for saved_query in (
            db.session.query(SavedQuery)
            .filter(SavedQuery.label == self.SAVED_QUERY_LABEL)
            .all()
        ):
            db.session.delete(saved_query)
        db.session.commit()
        if (user := security_manager.find_user(self.ROLE)) is not None:
            user.roles = []
            db.session.delete(user)
        db.session.commit()
        if (role := security_manager.find_role(self.ROLE)) is not None:
            db.session.delete(role)
            db.session.commit()

    def _make_source(self, suffix: str) -> Any:
        """Create and persist a probe ``SqlaTable`` on the examples database.

        Its ``datasource_access`` permission view-menu is materialized on
        insert, so :meth:`_grant_source_access` can reference it afterwards.
        """
        from superset.utils.core import get_example_default_schema
        from superset.utils.database import get_example_database

        source = SqlaTable(
            table_name=f"{self.SOURCE_PREFIX}{suffix}",
            schema=get_example_default_schema(),
            database=get_example_database(),
            sql="SELECT 1 AS one",
        )
        db.session.add(source)
        db.session.commit()
        return source

    def _grant_source_access(self, source: Any) -> None:
        role = security_manager.find_role(self.ROLE)
        pvm = security_manager.find_permission_view_menu(
            "datasource_access", source.perm
        )
        assert pvm is not None
        security_manager.add_permission_role(role, pvm)
        db.session.commit()

    def _grant_all_data_access(self) -> None:
        role = security_manager.find_role(self.ROLE)
        for perm_name in ("all_datasource_access", "all_database_access"):
            security_manager.add_permission_role(
                role,
                security_manager.find_permission_view_menu(perm_name, perm_name),
            )
        db.session.commit()

    def _rebound_chart_history(
        self, snapshot_source: Any, live_source: Any
    ) -> tuple[Any, str]:
        """Bind a chart to ``snapshot_source``, then rebind it to
        ``live_source``.

        The earliest (insert) version therefore carries ``snapshot_source``
        while the live row carries ``live_source`` — so a re-check of the live
        binding and a re-check of the snapshot binding reach different
        datasources.
        """
        from superset.daos.version import derive_version_uuid

        # The probe data sources are created by the caller before this runs, so
        # leftover cleanup happens in tearDown, not here (it would delete them).
        _persist_fixture_state()
        chart = Slice(
            slice_name=self.PROBE,
            datasource_id=snapshot_source.id,
            datasource_type="table",
            datasource_name=snapshot_source.table_name,
            viz_type="table",
        )
        db.session.add(chart)
        db.session.commit()  # insert version bound to snapshot_source
        entity_uuid = chart.uuid
        entity_id = chart.id

        chart.datasource_id = live_source.id
        chart.datasource_name = live_source.table_name
        db.session.commit()  # live row rebound to live_source

        ver_cls = version_class(Slice)
        earliest_tx = (
            db.session.query(ver_cls.transaction_id)
            .filter(ver_cls.id == entity_id, ver_cls.uuid == entity_uuid)
            .order_by(ver_cls.transaction_id.asc())
            .first()
        )
        assert earliest_tx is not None
        return entity_uuid, str(derive_version_uuid(entity_uuid, earliest_tx[0]))

    def _single_source_chart_history(
        self, source: Any, datasource_type: str = "table"
    ) -> tuple[Any, str]:
        """Bind a chart to ``source`` and give its history a second version."""
        from superset.daos.version import derive_version_uuid

        # The caller creates ``source`` before this runs; leftover cleanup is in
        # tearDown, not here (it would delete the source we are about to bind).
        _persist_fixture_state()
        chart = Slice(
            slice_name=self.PROBE,
            datasource_id=source.id,
            datasource_type=datasource_type,
            datasource_name=getattr(source, "name", str(source.id)),
            viz_type="table",
        )
        db.session.add(chart)
        db.session.commit()  # insert version
        entity_uuid = chart.uuid
        entity_id = chart.id

        chart.description = "a later edit, to give the history a second row"
        db.session.commit()

        ver_cls = version_class(Slice)
        earliest_tx = (
            db.session.query(ver_cls.transaction_id)
            .filter(ver_cls.id == entity_id, ver_cls.uuid == entity_uuid)
            .order_by(ver_cls.transaction_id.asc())
            .first()
        )
        assert earliest_tx is not None
        return entity_uuid, str(derive_version_uuid(entity_uuid, earliest_tx[0]))

    def _build_chart_history(self) -> tuple[Any, str]:
        """Create a chart bound to ``birth_names`` plus one later edit.

        Returns the chart uuid and the version_uuid of its first (insert)
        version. Every version carries the same datasource binding, so
        restoring any of them re-binds that datasource.
        """
        from superset.daos.version import derive_version_uuid

        self._drop_probe_and_role()  # defensive: clear any leftover
        _persist_fixture_state()
        source: SqlaTable = (
            db.session.query(SqlaTable)
            .filter(SqlaTable.table_name == "birth_names")
            .first()
        )
        assert source is not None

        chart = Slice(
            slice_name=self.PROBE,
            datasource_id=source.id,
            datasource_type="table",
            datasource_name=source.table_name,
            viz_type="table",
        )
        db.session.add(chart)
        db.session.commit()  # insert version (op=0)
        entity_uuid = chart.uuid
        entity_id = chart.id

        chart.slice_name = self.PROBE  # unchanged name, but force a 2nd version
        chart.description = "a later edit, to give the history a second row"
        db.session.commit()

        ver_cls = version_class(Slice)
        # Filter by (id, uuid): integer ids are reused across test entities.
        earliest_tx = (
            db.session.query(ver_cls.transaction_id)
            .filter(ver_cls.id == entity_id, ver_cls.uuid == entity_uuid)
            .order_by(ver_cls.transaction_id.asc())
            .first()
        )
        assert earliest_tx is not None
        return entity_uuid, str(derive_version_uuid(entity_uuid, earliest_tx[0]))

    def _make_editor_without_access(self, entity_uuid: Any) -> Any:
        from superset.subjects.utils import get_user_subject

        user = self.create_user_with_roles(
            self.ROLE,
            [self.ROLE],
            should_create_roles=True,  # Gamma copy WITHOUT data permissions
        )
        subject = get_user_subject(user.id)
        assert subject is not None
        chart = db.session.query(Slice).filter_by(uuid=entity_uuid).one()
        chart.editors = [subject]
        db.session.commit()
        return user

    def test_restore_refused_for_editor_without_datasource_access(self) -> None:
        """Mirror the update PUT: an editor lacking access to the restored
        datasource is refused the restore; granting access lets it proceed."""
        from superset.commands.chart.exceptions import ChartForbiddenError
        from superset.utils.core import override_user

        entity_uuid, version_uuid = self._build_chart_history()
        editor = self._make_editor_without_access(entity_uuid)

        with override_user(editor):
            security_manager.raise_for_editorship(
                db.session.query(Slice).filter_by(uuid=entity_uuid).one()
            )

        with override_user(editor):
            with pytest.raises(ChartForbiddenError):
                RestoreChartVersionCommand(entity_uuid, UUID(version_uuid)).run()
        db.session.rollback()

        role = security_manager.find_role(self.ROLE)
        security_manager.add_permission_role(
            role,
            security_manager.find_permission_view_menu(
                "all_datasource_access", "all_datasource_access"
            ),
        )
        db.session.commit()
        with override_user(editor):
            result = RestoreChartVersionCommand(entity_uuid, UUID(version_uuid)).run()
        assert result.entity.uuid == entity_uuid

    def test_restore_succeeds_for_admin_editor(self) -> None:
        """An admin (editor with full access) restores the same version; the
        datasource-access re-check is a no-op for a holder of the grant."""
        from superset.utils.core import override_user

        entity_uuid, version_uuid = self._build_chart_history()
        admin = self.get_user(ADMIN_USERNAME)

        with override_user(admin):
            result = RestoreChartVersionCommand(entity_uuid, UUID(version_uuid)).run()
        assert result.entity.uuid == entity_uuid

    def test_restore_denied_when_snapshot_datasource_forbidden(self) -> None:
        """The re-check authorizes the data source the SNAPSHOT names, not the
        one the live chart currently carries.

        The live row is bound to a source the editor can reach; the snapshot is
        bound to a different source the editor cannot. The restore must be
        refused on the snapshot's binding, exactly as the update PUT of that
        binding would be — a re-check that only looked at the live binding
        would wrongly allow it.
        """
        from superset.commands.chart.exceptions import ChartForbiddenError
        from superset.commands.chart.utils import raise_for_chart_datasource_access
        from superset.utils.core import override_user

        live_source = self._make_source("live")
        snapshot_source = self._make_source("snapshot")
        entity_uuid, version_uuid = self._rebound_chart_history(
            snapshot_source=snapshot_source, live_source=live_source
        )
        editor = self._make_editor_without_access(entity_uuid)
        self._grant_source_access(live_source)  # the live binding only

        # Precondition: the editor can reach the live binding, so the restore's
        # only possible reason to refuse is the snapshot's binding.
        with override_user(editor):
            raise_for_chart_datasource_access(live_source)

        with override_user(editor):
            with pytest.raises(ChartForbiddenError):
                RestoreChartVersionCommand(entity_uuid, UUID(version_uuid)).run()
        db.session.rollback()

    def test_restore_denied_when_snapshot_datasource_archived(self) -> None:
        """An archived (soft-deleted) data source the editor cannot reach is
        still authorized, not skipped.

        The restore write path reads and binds the snapshot's data source past
        the soft-delete visibility filter, so the access re-check resolves it
        the same way. An editor without a grant to the archived source is
        refused; the visibility-filtered lookup would instead have hidden the
        source and skipped the check.
        """
        from superset.commands.chart.exceptions import ChartForbiddenError
        from superset.utils.core import override_user

        source = self._make_source("archived")
        entity_uuid, version_uuid = self._single_source_chart_history(source)
        editor = self._make_editor_without_access(entity_uuid)

        # Archive the data source: the visibility-filtered lookup now hides it,
        # but the restore write path still reads and binds it.
        archived = db.session.query(SqlaTable).filter_by(id=source.id).one()
        archived.deleted_at = datetime.now(timezone.utc)
        db.session.commit()

        with override_user(editor):
            with pytest.raises(ChartForbiddenError):
                RestoreChartVersionCommand(entity_uuid, UUID(version_uuid)).run()
        db.session.rollback()

    def test_restore_denied_when_snapshot_bound_to_other_users_saved_query(
        self,
    ) -> None:
        """Saved-query ownership is re-checked before the datasource grant,
        mirroring UpdateChartCommand's ordering.

        The snapshot is bound to another user's saved query. The editor holds
        the data-access grant, so the datasource-access check alone would pass;
        the restore must still be refused because the editor is not the saved
        query's creator — the same refusal the update PUT applies.
        """
        from superset.commands.chart.exceptions import ChartForbiddenError
        from superset.models.sql_lab import SavedQuery
        from superset.utils.core import get_example_default_schema, override_user
        from superset.utils.database import get_example_database

        self._drop_probe_and_role()  # defensive: clear any leftover
        admin = self.get_user(ADMIN_USERNAME)
        example_db = get_example_database()
        saved_query = SavedQuery(
            db_id=example_db.id,
            label=self.SAVED_QUERY_LABEL,
            schema=get_example_default_schema(),
            sql="SELECT 1 AS one",
            created_by=admin,
            user=admin,
        )
        db.session.add(saved_query)
        db.session.commit()

        entity_uuid, version_uuid = self._single_source_chart_history(
            saved_query, datasource_type="saved_query"
        )
        editor = self._make_editor_without_access(entity_uuid)
        # Grant broad data access so the datasource-access check would pass;
        # the only remaining refusal is the saved-query ownership re-check.
        self._grant_all_data_access()

        with override_user(editor):
            with pytest.raises(ChartForbiddenError):
                RestoreChartVersionCommand(entity_uuid, UUID(version_uuid)).run()
        db.session.rollback()

    def test_restore_denied_when_snapshot_datasource_cannot_be_resolved(
        self,
    ) -> None:
        """The re-check fails closed when the snapshot's data source will not
        resolve to a bindable row.

        A saved query with no associated database cannot back a chart, so
        resolving it the way the write path does raises instead of returning a
        row. The editor passes the schema-level data-access grant, but there is
        no data source to authorize, so the restore must be refused rather than
        proceeding without the ownership/access re-check. An equivalent update
        refuses the same binding.
        """
        from superset.commands.chart.exceptions import ChartForbiddenError
        from superset.models.sql_lab import SavedQuery
        from superset.utils.core import get_example_default_schema, override_user

        self._drop_probe_and_role()  # defensive: clear any leftover
        admin = self.get_user(ADMIN_USERNAME)
        # A saved query owned by another user with NO associated database.
        saved_query = SavedQuery(
            db_id=None,
            label=self.SAVED_QUERY_LABEL,
            schema=get_example_default_schema(),
            sql="SELECT 1 AS one",
            created_by=admin,
            user=admin,
        )
        db.session.add(saved_query)
        db.session.commit()

        entity_uuid, version_uuid = self._single_source_chart_history(
            saved_query, datasource_type="saved_query"
        )
        editor = self._make_editor_without_access(entity_uuid)
        # Grant broad data access so the schema-level check would pass; the data
        # source still will not resolve, so the restore must fail closed.
        self._grant_all_data_access()

        with override_user(editor):
            with pytest.raises(ChartForbiddenError):
                RestoreChartVersionCommand(entity_uuid, UUID(version_uuid)).run()
        db.session.rollback()
