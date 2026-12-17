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

"""Pure tests for the version-history summariser used by the MCP tools."""

from datetime import datetime
from typing import Any, TYPE_CHECKING
from uuid import UUID

import pytest

from superset.mcp_service.utils.response_size_utils import get_response_size_bytes
from superset.mcp_service.version_history import (
    MAX_CHANGES_PER_VERSION,
    MAX_PAGE_SIZE,
    MAX_VALUE_CHARS,
    MAX_VERSION_PAGE_BYTES,
    summarise_versions,
)

if TYPE_CHECKING:
    from superset.mcp_service.common.version_schemas import (
        VersionChange,
        VersionSummary,
    )
    from superset.mcp_service.version_history import VersionPage


def _uuid(n: int) -> UUID:
    return UUID(int=n)


def _row(
    n: int,
    *,
    changes: list[dict[str, Any]] | None = None,
    changed_by: dict[str, Any] | None = None,
    operation_type: str = "update",
) -> dict[str, Any]:
    """A row shaped like ``VersionDAO.list_versions`` output (oldest first)."""
    return {
        "version_uuid": _uuid(n),
        "version_number": n,
        "transaction_id": 100 + n,
        "operation_type": operation_type,
        "issued_at": datetime(2026, 12, 1, 12, n),
        "changed_by": changed_by,
        "changes": changes or [],
    }


def _change(path: str, from_value: Any = None, to_value: Any = None) -> dict[str, Any]:
    return {
        "kind": "field",
        "operation": "edit",
        "path": ["params", path],
        "from_value": from_value,
        "to_value": to_value,
    }


def _rows(count: int) -> list[dict[str, Any]]:
    return [_row(n) for n in range(count)]


def test_versions_are_listed_newest_first() -> None:
    page: VersionPage = summarise_versions(_rows(3), page=1, page_size=20)

    assert [v.version_number for v in page.versions] == [2, 1, 0]
    assert page.total_count == 3
    assert page.has_more is False


def test_only_the_newest_version_is_current() -> None:
    page: VersionPage = summarise_versions(_rows(3), page=1, page_size=20)

    assert [v.is_current for v in page.versions] == [True, False, False]


def test_second_page_continues_with_older_versions() -> None:
    first: VersionPage = summarise_versions(_rows(5), page=1, page_size=2)
    second: VersionPage = summarise_versions(_rows(5), page=2, page_size=2)
    last: VersionPage = summarise_versions(_rows(5), page=3, page_size=2)

    assert [v.version_number for v in first.versions] == [4, 3]
    assert first.has_more is True
    assert [v.version_number for v in second.versions] == [2, 1]
    assert second.has_more is True
    assert [v.version_number for v in last.versions] == [0]
    assert last.has_more is False
    assert last.total_count == 5


def test_page_past_the_end_is_empty() -> None:
    page: VersionPage = summarise_versions(_rows(2), page=3, page_size=2)

    assert page.versions == []
    assert page.has_more is False


def test_page_size_is_capped() -> None:
    page: VersionPage = summarise_versions(
        _rows(MAX_PAGE_SIZE + 10), page=1, page_size=500
    )

    assert MAX_PAGE_SIZE == 50
    assert len(page.versions) == MAX_PAGE_SIZE
    assert page.has_more is True


def test_previous_version_uuid_crosses_a_page_boundary() -> None:
    page: VersionPage = summarise_versions(_rows(4), page=1, page_size=2)

    # Newest-first page holds versions 3 and 2; version 2's predecessor (1)
    # is on the next page but must still be named.
    assert page.versions[0].previous_version_uuid == str(_uuid(2))
    assert page.versions[1].previous_version_uuid == str(_uuid(1))


def test_oldest_version_has_no_previous() -> None:
    page: VersionPage = summarise_versions(_rows(2), page=1, page_size=20)

    assert page.versions[-1].previous_version_uuid is None


def test_changes_are_capped_and_counted() -> None:
    changes: list[dict[str, Any]] = [
        _change(f"p{i}", i, i + 1) for i in range(MAX_CHANGES_PER_VERSION + 3)
    ]
    page: VersionPage = summarise_versions(
        [_row(0, changes=changes)], page=1, page_size=20
    )

    version: VersionSummary = page.versions[0]
    assert MAX_CHANGES_PER_VERSION == 10
    assert len(version.changes) == MAX_CHANGES_PER_VERSION
    assert version.changes_omitted == 3


def test_values_are_compact_json() -> None:
    change: dict[str, Any] = _change(
        "adhoc_filters", "CA", {"op": "IN", "values": [1, 2]}
    )
    page: VersionPage = summarise_versions(
        [_row(0, changes=[change])], page=1, page_size=20
    )

    rendered: VersionChange = page.versions[0].changes[0]
    assert rendered.from_value == '"CA"'
    assert rendered.to_value == '{"op":"IN","values":[1,2]}'
    assert rendered.path == ["params", "adhoc_filters"]


def test_null_values_stay_null() -> None:
    page: VersionPage = summarise_versions(
        [_row(0, changes=[_change("x", None, 1)])], page=1, page_size=20
    )

    assert page.versions[0].changes[0].from_value is None


def test_long_values_are_truncated_with_an_ellipsis() -> None:
    change: dict[str, Any] = _change("sql", "a" * 1000, "b")
    page: VersionPage = summarise_versions(
        [_row(0, changes=[change])], page=1, page_size=20
    )

    value: str | None = page.versions[0].changes[0].from_value
    assert value is not None
    assert len(value) == MAX_VALUE_CHARS
    assert MAX_VALUE_CHARS == 200
    assert value.endswith("…")


def test_restore_headline_becomes_restored_from() -> None:
    meta: dict[str, Any] = {
        "kind": "__meta__",
        "operation": "announce",
        "path": ["__meta__"],
        "from_value": None,
        "to_value": {"version_uuid": str(_uuid(0)), "version_number": 0},
    }
    rows: list[dict[str, Any]] = [
        _row(0),
        _row(1, changes=[meta, _change("viz_type", "bar", "line")]),
    ]
    page: VersionPage = summarise_versions(rows, page=1, page_size=20)

    newest: VersionSummary = page.versions[0]
    assert newest.restored_from is not None
    assert newest.restored_from.version_uuid == str(_uuid(0))
    assert newest.restored_from.version_number == 0
    assert [c.kind for c in newest.changes] == ["field"]
    assert newest.changes_omitted == 0
    assert page.versions[1].restored_from is None


def test_headline_without_restore_payload_is_dropped_not_surfaced() -> None:
    meta: dict[str, Any] = {
        "kind": "__meta__",
        "operation": "announce",
        "path": ["__meta__"],
        "from_value": None,
        "to_value": {"source": "import"},
    }
    page: VersionPage = summarise_versions(
        [_row(0, changes=[meta])], page=1, page_size=20
    )

    assert page.versions[0].restored_from is None
    assert page.versions[0].changes == []


@pytest.mark.parametrize(
    ("changed_by", "expected"),
    [
        ({"id": 7, "first_name": "Jane", "last_name": "Doe"}, "Jane Doe"),
        ({"id": 7, "first_name": "Jane", "last_name": ""}, "Jane"),
        ({"id": 7, "first_name": "", "last_name": ""}, None),
        (None, None),
    ],
)
def test_changed_by_is_a_display_name_only(
    changed_by: dict[str, Any] | None, expected: str | None
) -> None:
    page: VersionPage = summarise_versions(
        [_row(0, changed_by=changed_by)], page=1, page_size=20
    )

    assert page.versions[0].changed_by == expected


def test_version_fields_are_carried_over() -> None:
    page: VersionPage = summarise_versions(
        [_row(0, operation_type="baseline")], page=1, page_size=20
    )

    version: VersionSummary = page.versions[0]
    assert version.version_uuid == str(_uuid(0))
    assert version.operation_type == "baseline"
    assert version.issued_at == datetime(2026, 12, 1, 12, 0)


def test_redaction_keeps_only_the_kind_and_operation() -> None:
    change: dict[str, Any] = _change("adhoc_filters", "CA", "US")
    page: VersionPage = summarise_versions(
        [_row(0, changes=[change])], page=1, page_size=20, redact_data_model=True
    )

    rendered: VersionChange = page.versions[0].changes[0]
    assert rendered.kind == "field"
    assert rendered.operation == "edit"
    assert rendered.path == []
    assert rendered.from_value is None
    assert rendered.to_value is None


def test_redaction_drops_user_written_layout_ids_from_paths() -> None:
    change: dict[str, Any] = {
        "kind": "chart",
        "operation": "add",
        "path": ["private_dataset.salary_column", "children"],
        "from_value": None,
        "to_value": "CHART-1",
    }
    page: VersionPage = summarise_versions(
        [_row(0, changes=[change])], page=1, page_size=20, redact_data_model=True
    )

    assert "salary" not in page.versions[0].model_dump_json()


def test_individually_oversized_version_keeps_handles_and_counts_omitted_changes() -> (
    None
):
    """A huge change path must not block progress through the history."""
    rows: list[dict[str, Any]] = [
        _row(0),
        _row(1, changes=[_change("small"), _change("界" * 50_000)]),
    ]
    page: VersionPage = summarise_versions(rows, page=1, page_size=20)
    version: VersionSummary = page.versions[0]

    assert page.truncated is True
    assert version.version_uuid == str(_uuid(1))
    assert version.previous_version_uuid == str(_uuid(0))
    assert version.changes_omitted == 1
    assert [change.path for change in version.changes] == [["params", "small"]]
    assert (
        get_response_size_bytes([v.model_dump() for v in page.versions])
        <= MAX_VERSION_PAGE_BYTES
    )
    assert [v.version_number for v in page.versions] == [1, 0]
    assert page.has_more is False
    assert page.next_offset is None


def test_offset_overrides_page_and_preserves_boundary_handles() -> None:
    """Continuation resumes at the first unreturned version."""
    page: VersionPage = summarise_versions(_rows(5), page=99, page_size=2, offset=1)

    assert [v.version_number for v in page.versions] == [3, 2]
    assert page.versions[-1].previous_version_uuid == str(_uuid(1))
    assert page.has_more is True
    assert page.next_offset == 3
    assert page.truncated is False


@pytest.mark.parametrize("offset", [0, 10])
def test_empty_offset_page_has_no_continuation(offset: int) -> None:
    """Empty history and past-end cursors terminate."""
    page: VersionPage = summarise_versions([], page=1, page_size=20, offset=offset)

    assert page.versions == []
    assert page.next_offset is None
    assert page.has_more is False
    assert page.truncated is False


def test_byte_budget_leaves_room_for_the_largest_envelope() -> None:
    """Identity, paging and message fields must fit beside a full page."""
    from superset.mcp_service.common.version_schemas import VersionListResponse
    from superset.mcp_service.constants import DEFAULT_MAX_RESPONSE_BYTES

    # dashboard_title is String(500); astral characters escape to 12 bytes.
    envelope: VersionListResponse = VersionListResponse(
        success=True,
        object_id=2**31 - 1,
        object_uuid=str(_uuid(2**64)),
        object_name="😀" * 500,
        total_count=10**6,
        page=10**6,
        page_size=MAX_PAGE_SIZE,
        has_more=True,
        returned_count=MAX_PAGE_SIZE,
        truncated=True,
        next_offset=10**6,
        message="x" * 400,  # Redaction notice plus continuation hint.
    )

    assert (
        get_response_size_bytes(envelope) + MAX_VERSION_PAGE_BYTES
        <= DEFAULT_MAX_RESPONSE_BYTES
    )
