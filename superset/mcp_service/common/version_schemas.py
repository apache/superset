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

"""Response models shared by the version-history tools."""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, Field, field_validator


class VersionRef(BaseModel):
    """A version handle and its display number."""

    version_uuid: str = Field(description="Version UUID, the restore handle")
    version_number: int = Field(
        description="0-based position in the history, oldest first"
    )


class VersionChange(BaseModel):
    """One field-level change recorded for a version."""

    kind: str = Field(description="Change category, e.g. 'filter' or 'field'")
    operation: str = Field(description="'add', 'remove', 'move', 'edit' or 'update'")
    path: list[str | int] = Field(description="Location of the change")
    from_value: str | None = Field(
        None, description="Compact JSON before the change (max 200 chars)"
    )
    to_value: str | None = Field(
        None, description="Compact JSON after the change (max 200 chars)"
    )


class VersionSummary(BaseModel):
    """One saved version, newest first in a list response."""

    version_uuid: str = Field(description="Pass to restore_*_version")
    version_number: int = Field(
        description="0-based position in the history, oldest first"
    )
    is_current: bool = Field(description="True for the live version")
    operation_type: str = Field(description="'baseline', 'update' or 'delete'")
    issued_at: datetime | None = Field(None, description="UTC save time")
    changed_by: str | None = Field(
        None, description="Display name of the editor; null for a system change"
    )
    restored_from: VersionRef | None = Field(
        None, description="Set when this version was a restore of an earlier one"
    )
    previous_version_uuid: str | None = Field(
        None,
        description=(
            "The version just before this one. Restoring it replaces the whole "
            "object, discarding this and all later versions. Null for the "
            "oldest kept version."
        ),
    )
    changes: list[VersionChange] = Field(
        default_factory=list, description="Up to 10 changes in this version"
    )
    changes_omitted: int = Field(0, description="Changes left out of 'changes'")


class VersionListResponse(BaseModel):
    """Result of the list_*_versions tools."""

    success: bool = Field(description="Whether the history was read")
    object_id: int | None = Field(None, description="Id of the versioned object")
    object_uuid: str | None = Field(None, description="UUID of the versioned object")
    object_name: str | None = Field(None, description="Name of the versioned object")
    total_count: int = Field(0, description="Versions kept for this object")
    page: int = Field(1, description="Requested page; ignored when offset is set")
    page_size: int = Field(20, description="Versions per page")
    has_more: bool = Field(False, description="Whether older versions remain")
    returned_count: int = Field(0, description="Versions returned in this response")
    truncated: bool = Field(False, description="Page or changes cut by the byte budget")
    next_offset: int | None = Field(
        None, description="Pass as offset to continue; null at the end"
    )
    versions: list[VersionSummary] = Field(
        default_factory=list, description="Versions on this page, newest first"
    )
    message: str | None = Field(None, description="Human-readable note")
    error: str | None = Field(None, description="Error message if failed")
    error_type: str | None = Field(None, description="Stable error code if failed")
    permission_denied: bool = Field(
        False, description="True when the caller may not see the history; do not retry"
    )


class RestoreVersionResponse(BaseModel):
    """Result of the restore_*_version tools."""

    success: bool = Field(description="Whether the restore was saved")
    object_id: int | None = Field(None, description="Id of the versioned object")
    object_uuid: str | None = Field(None, description="UUID of the versioned object")
    object_name: str | None = Field(
        None, description="Name of the versioned object after the restore"
    )
    restored_to: VersionRef | None = Field(None, description="The version restored")
    new_version: VersionRef | None = Field(
        None, description="The new version the restore created"
    )
    removed_chart_ids: list[int] | None = Field(
        None, description="Dashboard only: charts taken off the dashboard"
    )
    reattached_chart_ids: list[int] | None = Field(
        None, description="Dashboard only: charts put back on the dashboard"
    )
    skipped_chart_ids: list[int] | None = Field(
        None,
        description="Dashboard only: charts in that version that no longer exist",
    )
    skipped_placements: list[str] | None = Field(
        None,
        description=(
            "Canvas only: placements left out because their widgets no "
            "longer exist or cannot be placed by the caller"
        ),
    )
    message: str | None = Field(None, description="Human-readable outcome")
    error: str | None = Field(None, description="Error message if failed")
    error_type: str | None = Field(None, description="Stable error code if failed")
    permission_denied: bool = Field(
        False, description="True when the caller may not restore; do not retry"
    )
    retryable: bool = Field(
        False, description="True when the same restore can safely be retried"
    )


class VersionObjectRequest(BaseModel):
    """Identifier shared by the version tool requests."""

    identifier: int | str = Field(
        ...,
        description="Numeric ID or UUID string (not a name or slug).",
    )

    @field_validator("identifier", mode="before")
    @classmethod
    def validate_identifier(cls, value: object) -> object:
        """Accept an integer id, a decimal string or a UUID string.

        bool is a subclass of int, so ``true`` would coerce to id 1 and target
        the wrong object; names and slugs are not identifiers here.
        """
        if isinstance(value, bool):
            raise ValueError("identifier must be an integer ID or UUID string")
        if isinstance(value, str) and not value.isdecimal():
            try:
                UUID(value)
            except ValueError as ex:
                raise ValueError(
                    "identifier must be an integer ID or UUID string"
                ) from ex
        return value


class ListVersionsRequestFields(VersionObjectRequest):
    """Paging fields shared by the list version tools."""

    page: int = Field(
        1,
        ge=1,
        description="1-based; restart if total_count changes.",
    )
    page_size: int = Field(20, ge=1, le=50, description="Max versions.")
    offset: int | None = Field(
        None,
        ge=0,
        description="next_offset overrides page.",
    )


class RestoreVersionRequestFields(VersionObjectRequest):
    """Fields shared by the restore version tools."""

    version_uuid: str = Field(
        ...,
        description=(
            "version_uuid of the version to restore, from the list tool. "
            "Never the current version."
        ),
    )
