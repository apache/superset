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
"""Integration tests for the doctor apply and undo endpoints.

Apply and undo a chart's cache_timeout through /api/v1/doctor/actions against
the real version history tables.
"""

from __future__ import annotations

from typing import Any

import pytest

from superset.extensions import db
from superset.models.slice import Slice
from tests.integration_tests.base_tests import SupersetTestCase
from tests.integration_tests.conftest import with_feature_flags
from tests.integration_tests.constants import ADMIN_USERNAME
from tests.integration_tests.fixtures.birth_names_dashboard import (  # noqa: F401
    load_birth_names_dashboard_with_slices,
    load_birth_names_data,
)

URL = "/api/v1/doctor/actions"


class TestDoctorActionsApi(SupersetTestCase):
    @pytest.fixture(autouse=True)
    def _load_data(self, load_birth_names_dashboard_with_slices):  # noqa: PT004, F811
        pass

    def _chart(self) -> Slice:
        db.session.expire_all()
        return db.session.query(Slice).filter(Slice.slice_name == "Girls").one()

    def _suggestion(self, chart: Slice, **extra: Any) -> dict[str, Any]:
        return {
            "object_type": "chart",
            "object_id": chart.id,
            "field": "cache_timeout",
            "current": chart.cache_timeout,
            "proposed": 3600,
            **extra,
        }

    @with_feature_flags(DOCTOR_UI=True, VERSION_HISTORY=True)
    def test_apply_then_undo_restores_the_cache_timeout(self) -> None:
        # Commit the fixture's pending inserts in their own transaction, so the
        # apply gets a version of its own (see charts/version_restore_tests.py).
        db.session.commit()
        chart = self._chart()
        original = chart.cache_timeout
        assert original != 3600
        self.login(ADMIN_USERNAME)

        # expected is the chart's own value the check saw, null when it has none.
        rv = self.client.post(
            f"{URL}/apply",
            json=self._suggestion(chart, expected=chart.cache_timeout),
        )
        assert rv.status_code == 200, rv.data
        record = rv.json["result"]
        assert (record["concurrent_edit"], record["warning"]) == (False, "")
        assert self._chart().cache_timeout == 3600

        rv = self.client.get(f"{URL}/recent")
        assert rv.status_code == 200, rv.data
        assert record in rv.json["result"]["changes"]

        rv = self.client.post(f"{URL}/undo", json=record)
        assert rv.status_code == 200, rv.data
        assert rv.json["result"]["value"] == original
        assert self._chart().cache_timeout == original

        # The applied version is no longer live, so a second undo is refused.
        rv = self.client.post(f"{URL}/undo", json=record)
        assert rv.status_code == 409, rv.data
        assert self._chart().cache_timeout == original

        rv = self.client.get(f"{URL}/recent")
        assert record not in rv.json["result"]["changes"]

    @with_feature_flags(DOCTOR_UI=True, VERSION_HISTORY=True)
    def test_apply_refuses_a_value_changed_since_the_check(self) -> None:
        db.session.commit()
        chart = self._chart()
        self.login(ADMIN_USERNAME)

        # The check saw 12345, but the chart holds another value now.
        rv = self.client.post(
            f"{URL}/apply", json=self._suggestion(chart, expected=12345)
        )

        assert rv.status_code == 409, rv.data
        assert "changed since the check ran" in rv.json["message"]
        assert self._chart().cache_timeout == chart.cache_timeout
