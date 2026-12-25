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
from __future__ import annotations

from dataclasses import asdict
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from pytest_mock import MockerFixture

from superset import security_manager
from superset.doctor.actions import AppliedChange, NOT_GIVEN, StaleError, Suggestion
from superset.extensions import event_logger
from superset.security.manager import SupersetSecurityManager

URL = "/api/v1/doctor/actions"
SUGGESTION: dict[str, Any] = {
    "object_type": "chart",
    "object_id": 1,
    "field": "cache_timeout",
    "current": None,
    "proposed": 3600,
}


@pytest.fixture
def flag_on(mocker: MockerFixture) -> None:
    mocker.patch("superset.views.base_api.is_feature_enabled", return_value=True)


def test_doctor_is_admin_only() -> None:
    sm = SupersetSecurityManager.__new__(SupersetSecurityManager)
    for permission in ("can_read", "can_write"):
        pvm = SimpleNamespace(
            permission=SimpleNamespace(name=permission),
            view_menu=SimpleNamespace(name="Doctor"),
        )
        assert sm._is_admin_only(pvm)


@pytest.mark.parametrize(
    ("method", "path", "permission"),
    [
        ("post", "apply", "can_write"),
        ("post", "undo", "can_write"),
        # Listing changes only reads, like the findings GET.
        ("get", "recent", "can_read"),
        ("get", "measure", "can_read"),
    ],
)
def test_permissions(
    client: Any,
    mocker: MockerFixture,
    flag_on: None,
    method: str,
    path: str,
    permission: str,
) -> None:
    mocker.patch(
        "flask_appbuilder.security.decorators.verify_jwt_in_request",
        return_value=True,
    )
    mocker.patch.object(security_manager, "is_item_public", return_value=False)
    has_access = mocker.patch.object(security_manager, "has_access", return_value=False)
    apply = mocker.patch("superset.doctor.actions_api.apply_suggestion")

    response = getattr(client, method)(f"{URL}/{path}", json=SUGGESTION)

    assert response.status_code == 403
    has_access.assert_called_with(permission, "Doctor")
    apply.assert_not_called()


def test_not_found_when_flag_off(
    client: Any, full_api_access: None, mocker: MockerFixture
) -> None:
    mocker.patch("superset.views.base_api.is_feature_enabled", return_value=False)
    apply = mocker.patch("superset.doctor.actions_api.apply_suggestion")
    assert client.post(f"{URL}/apply", json=SUGGESTION).status_code == 404
    apply.assert_not_called()


def test_apply(
    client: Any, full_api_access: None, flag_on: None, mocker: MockerFixture
) -> None:
    record = AppliedChange(
        Suggestion(**SUGGESTION), str(uuid4()), str(uuid4()), str(uuid4()), "t"
    )
    apply = mocker.patch(
        "superset.doctor.actions_api.apply_suggestion", return_value=record
    )

    response = client.post(f"{URL}/apply", json=SUGGESTION)

    assert response.status_code == 200
    assert apply.call_args.args == (Suggestion(**SUGGESTION), NOT_GIVEN, None)
    assert response.json["result"]["restore_version_uuid"] == (
        record.restore_version_uuid
    )


@pytest.mark.parametrize("expected", [None, 60])
def test_apply_passes_expected(
    client: Any,
    full_api_access: None,
    flag_on: None,
    mocker: MockerFixture,
    expected: int | None,
) -> None:
    record = AppliedChange(
        Suggestion(**SUGGESTION), str(uuid4()), str(uuid4()), str(uuid4()), "t"
    )
    apply = mocker.patch(
        "superset.doctor.actions_api.apply_suggestion", return_value=record
    )

    response = client.post(f"{URL}/apply", json={**SUGGESTION, "expected": expected})

    assert response.status_code == 200
    assert apply.call_args.args == (Suggestion(**SUGGESTION), expected, None)


@pytest.mark.parametrize("effective", [None, 10])
def test_apply_passes_effective(
    client: Any,
    full_api_access: None,
    flag_on: None,
    mocker: MockerFixture,
    effective: int | None,
) -> None:
    record = AppliedChange(
        Suggestion(**SUGGESTION), str(uuid4()), str(uuid4()), str(uuid4()), "t"
    )
    apply = mocker.patch(
        "superset.doctor.actions_api.apply_suggestion", return_value=record
    )

    response = client.post(f"{URL}/apply", json={**SUGGESTION, "effective": effective})

    assert response.status_code == 200
    assert apply.call_args.args == (Suggestion(**SUGGESTION), NOT_GIVEN, effective)


def test_apply_rejects_a_non_integer_effective(
    client: Any, full_api_access: None, flag_on: None, mocker: MockerFixture
) -> None:
    apply = mocker.patch("superset.doctor.actions_api.apply_suggestion")
    response = client.post(f"{URL}/apply", json={**SUGGESTION, "effective": "10"})
    assert response.status_code == 400
    apply.assert_not_called()


def test_apply_rejects_bad_payload(
    client: Any, full_api_access: None, flag_on: None, mocker: MockerFixture
) -> None:
    apply = mocker.patch("superset.doctor.actions_api.apply_suggestion")
    response = client.post(f"{URL}/apply", json={**SUGGESTION, "field": "params"})
    assert response.status_code == 400
    apply.assert_not_called()


def test_apply_stale_is_conflict(
    client: Any, full_api_access: None, flag_on: None, mocker: MockerFixture
) -> None:
    mocker.patch(
        "superset.doctor.actions_api.apply_suggestion",
        side_effect=StaleError("changed"),
    )
    response = client.post(f"{URL}/apply", json=SUGGESTION)
    assert response.status_code == 409
    assert response.json["message"] == "changed"


def test_undo(
    client: Any, full_api_access: None, flag_on: None, mocker: MockerFixture
) -> None:
    undo = mocker.patch(
        "superset.doctor.actions_api.undo",
        return_value={"value": None, "warning": ""},
    )
    payload = {
        "suggestion": SUGGESTION,
        "object_uuid": str(uuid4()),
        "applied_version_uuid": str(uuid4()),
        "restore_version_uuid": str(uuid4()),
        "applied_at": "2026-12-09T00:00:00",
    }

    response = client.post(f"{URL}/undo", json=payload)

    assert response.status_code == 200
    assert response.json["result"] == {"value": None, "warning": ""}
    record = undo.call_args.args[0]
    assert record.restore_version_uuid == payload["restore_version_uuid"]
    assert record.suggestion == Suggestion(**SUGGESTION)

    # The page sends the apply response back unchanged, warning fields too.
    response = client.post(
        f"{URL}/undo",
        json={
            **payload,
            "concurrent_edit": True,
            "warning": "w",
            "log_id": 7,
            "effective": 10,
            "stale": True,
        },
    )
    assert response.status_code == 200
    assert undo.call_args.args[0].concurrent_edit is True
    assert undo.call_args.args[0].log_id == 7
    assert undo.call_args.args[0].effective == 10
    assert undo.call_args.args[0].stale is True


def test_measure(
    client: Any, full_api_access: None, flag_on: None, mocker: MockerFixture
) -> None:
    measure = mocker.patch(
        "superset.doctor.actions_api.measure",
        return_value={"status": "not_enough_data"},
    )
    response = client.get(
        f"{URL}/measure?object_type=chart&object_id=3"
        "&since=2026-12-01T00:00:00Z&log_id=42"
    )
    assert response.status_code == 200
    assert response.json["result"] == {"status": "not_enough_data"}
    kwargs = measure.call_args.kwargs
    assert (kwargs["object_type"], kwargs["object_id"]) == ("chart", 3)
    assert kwargs["log_id"] == 42
    assert kwargs["since"].tzinfo is not None
    # Datasets are not supported yet.
    response = client.get(
        f"{URL}/measure?object_type=dataset&object_id=3"
        "&since=2026-12-01T00:00:00Z&log_id=42"
    )
    assert response.status_code == 400


def test_apply_and_undo_log_the_record_for_recent(
    client: Any, full_api_access: None, flag_on: None, mocker: MockerFixture
) -> None:
    # A change saved with a warning is a success and is logged too.
    record = AppliedChange(
        Suggestion(**SUGGESTION),
        str(uuid4()),
        str(uuid4()),
        str(uuid4()),
        "t",
        warning="w",
    )
    mocker.patch("superset.doctor.actions_api.apply_suggestion", return_value=record)
    mocker.patch(
        "superset.doctor.actions_api.undo",
        return_value={"value": None, "warning": "reverted"},
    )
    log = mocker.patch.object(event_logger, "log_with_context")

    response = client.post(f"{URL}/apply", json=SUGGESTION)
    assert response.status_code == 200
    assert response.json["result"]["warning"] == "w"
    assert log.call_args.kwargs["applied"] == asdict(record)

    # An undo with a warning is still a success, logged for recent.
    response = client.post(f"{URL}/undo", json=asdict(record))
    assert response.status_code == 200
    assert response.json["result"]["warning"] == "reverted"
    assert log.call_args.kwargs["undone"] == record.applied_version_uuid


def test_refused_apply_logs_no_record(
    client: Any, full_api_access: None, flag_on: None, mocker: MockerFixture
) -> None:
    mocker.patch(
        "superset.doctor.actions_api.apply_suggestion",
        side_effect=StaleError("changed"),
    )
    log = mocker.patch.object(event_logger, "log_with_context")
    client.post(f"{URL}/apply", json=SUGGESTION)
    assert "applied" not in log.call_args.kwargs


def test_recent(
    client: Any, full_api_access: None, flag_on: None, mocker: MockerFixture
) -> None:
    mocker.patch(
        "superset.doctor.actions_api.recent",
        return_value={"changes": [], "notes": [], "capped": False},
    )
    response = client.get(f"{URL}/recent")
    assert response.status_code == 200
    assert response.json["result"] == {"changes": [], "notes": [], "capped": False}
