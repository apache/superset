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
from typing import Any

from flask_babel import lazy_gettext as _
from marshmallow import fields, Schema, validate

from superset.commands.dashboard.saved_view.resolve import (
    ResolvedDashboardSavedView,
)
from superset.models.dashboard_saved_view import DashboardSavedView

NAME_MAX_LENGTH = 250

name_field_description = "The view name, unique per user and dashboard"
data_mask_description = (
    "Native filter selections keyed by filter ID, in the dashboard's data mask "
    "shape ({extraFormData, filterState, ownState}). Entries for unknown "
    "filters, cross filters and chart customizations are ignored."
)
is_default_description = "Open the dashboard with this view for the current user"


class DashboardSavedViewPostSchema(Schema):
    name = fields.String(
        required=True,
        validate=[
            validate.Length(1, NAME_MAX_LENGTH),
            validate.Regexp(r"\S", error=_("Name cannot be blank.")),
        ],
        metadata={"description": name_field_description},
    )
    data_mask = fields.Dict(
        required=True,
        keys=fields.String(),
        values=fields.Dict(),
        metadata={"description": data_mask_description},
    )
    is_default = fields.Boolean(
        load_default=False, metadata={"description": is_default_description}
    )


class DashboardSavedViewPutSchema(Schema):
    name = fields.String(
        validate=[
            validate.Length(1, NAME_MAX_LENGTH),
            validate.Regexp(r"\S", error=_("Name cannot be blank.")),
        ],
        metadata={"description": name_field_description},
    )
    data_mask = fields.Dict(
        keys=fields.String(),
        values=fields.Dict(),
        metadata={"description": data_mask_description},
    )
    is_default = fields.Boolean(metadata={"description": is_default_description})


class DashboardSavedViewResponseSchema(Schema):
    id = fields.String(metadata={"description": "The view UUID"})
    name = fields.String(metadata={"description": name_field_description})
    is_default = fields.Boolean(metadata={"description": is_default_description})
    data_mask = fields.Dict(
        metadata={"description": "The saved native filter selections"}
    )
    filter_names = fields.Dict(
        keys=fields.String(),
        values=fields.String(),
        metadata={"description": "Each saved filter's name when the view was saved"},
    )
    changed_on = fields.DateTime(metadata={"description": "Last change"})


class DashboardSavedViewSkippedFilterSchema(Schema):
    filter_id = fields.String()
    filter_name = fields.String()
    reason = fields.String(
        validate=validate.OneOf(["filter_removed", "values_missing"]),
        metadata={
            "description": "filter_removed: the filter is no longer on the "
            "dashboard. values_missing: some saved values no longer exist."
        },
    )
    values = fields.List(
        fields.Raw(), metadata={"description": "The values that were skipped"}
    )


class DashboardSavedViewResolvedSchema(Schema):
    view = fields.Nested(DashboardSavedViewResponseSchema)
    data_mask = fields.Dict(
        metadata={
            "description": "The selections to apply: the view's selections "
            "without the skipped filters and values"
        }
    )
    skipped = fields.List(fields.Nested(DashboardSavedViewSkippedFilterSchema))


def serialize_view(view: DashboardSavedView) -> dict[str, Any]:
    return {
        "id": str(view.uuid),
        "name": view.name,
        "is_default": bool(view.is_default),
        "data_mask": view.data_mask,
        "filter_names": view.filter_names,
        "changed_on": view.changed_on.isoformat() if view.changed_on else None,
    }


def serialize_resolved(resolved: ResolvedDashboardSavedView) -> dict[str, Any]:
    return {
        "view": serialize_view(resolved.view),
        "data_mask": resolved.data_mask,
        "skipped": resolved.skipped,
    }
