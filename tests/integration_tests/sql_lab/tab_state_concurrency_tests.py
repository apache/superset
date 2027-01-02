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
Two overlapping PUTs to one SQL Lab tab keep both of their ``extra_json`` keys.

The requests run in their own threads, so each has its own session and database
connection. SQLite is skipped: it ignores ``FOR UPDATE``, so the merge isn't
protected there.
"""

from __future__ import annotations

from concurrent.futures import Future, ThreadPoolExecutor
from threading import Event
from typing import Any
from unittest.mock import patch

import pytest

from superset import db, security_manager
from superset.models.sql_lab import TabState
from superset.utils import json
from superset.views.sql_lab import views
from tests.integration_tests.constants import ADMIN_USERNAME
from tests.integration_tests.test_app import app, login

AUTOSAVE: dict[str, int] = {"updatedAt": 2, "version": 1}
POSITION: dict[str, int] = {"position": 3}


def _put_extra_json(tab_state_id: int, extra_json: dict[str, int]) -> int:
    """Send ``extra_json`` as the SQL Lab client does, and return the status."""
    with app.test_client() as client:
        login(client, username=ADMIN_USERNAME)
        response = client.put(
            f"/tabstateview/{tab_state_id}",
            data={"extra_json": json.dumps(json.dumps(extra_json))},
        )
        return response.status_code


@pytest.mark.usefixtures("app_context")
@pytest.mark.parametrize(
    "first, second",
    [
        pytest.param(AUTOSAVE, POSITION, id="position_save_during_autosave"),
        pytest.param(POSITION, AUTOSAVE, id="autosave_during_position_save"),
    ],
)
def test_overlapping_puts_keep_both_extra_json_changes(
    first: dict[str, int], second: dict[str, int]
) -> None:
    """
    The first PUT is held between its merge and its write while the second one
    runs. Without the row lock the second PUT commits in that gap and the first
    then overwrites it with a merge of the older value.
    """
    if db.engine.dialect.name not in {"postgresql", "mysql"}:
        pytest.skip("requires PostgreSQL or MySQL row locks")

    admin = security_manager.find_user(ADMIN_USERNAME)
    tab_state = TabState(
        user_id=admin.id,
        label="concurrent saves",
        extra_json=json.dumps({"updatedAt": 1, "version": 1}),
    )
    db.session.add(tab_state)
    db.session.commit()
    tab_state_id: int = tab_state.id

    merge = views._merge_extra_json
    first_merged = Event()
    second_merging = Event()
    second_done = Event()

    def held_merge(tab_id: int, extra_json: Any) -> Any:
        """Merge for real, keeping the first request in the gap before its write."""
        if json.loads(extra_json) == second:
            second_merging.set()
            return merge(tab_id, extra_json)
        merged = merge(tab_id, extra_json)
        first_merged.set()
        assert second_merging.wait(timeout=30), "the second PUT never merged"
        # With the row lock the second PUT can't finish until this one commits,
        # so this times out; without it, it finishes at once.
        second_done.wait(timeout=2)
        return merged

    def second_put() -> int:
        assert first_merged.wait(timeout=30), "the first PUT never merged"
        try:
            return _put_extra_json(tab_state_id, second)
        finally:
            second_done.set()

    try:
        with (
            patch.object(views, "_merge_extra_json", held_merge),
            ThreadPoolExecutor(max_workers=2) as executor,
        ):
            requests: list[Future[int]] = [
                executor.submit(_put_extra_json, tab_state_id, first),
                executor.submit(second_put),
            ]
            assert [request.result(timeout=60) for request in requests] == [200, 200]

        db.session.rollback()
        saved = db.session.query(TabState.extra_json).filter_by(id=tab_state_id)
        assert json.loads(saved.scalar()) == {**AUTOSAVE, **POSITION}
    finally:
        db.session.rollback()
        db.session.query(TabState).filter_by(id=tab_state_id).delete()
        db.session.commit()
