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
import logging
from functools import partial
from typing import Any

from flask_appbuilder.models.sqla import Model
from marshmallow import ValidationError

from superset import db
from superset.commands.base import BaseCommand, UpdateMixin
from superset.commands.tag.exceptions import (
    TagInvalidError,
    TagNotFoundError,
    TagUpdateFailedError,
    TagUpdateForbiddenValidationError,
)
from superset.commands.tag.utils import (
    current_user_can_change_tag_details,
    on_tag_error,
    to_object_model,
    to_object_type,
)
from superset.commands.utils import current_user_can_modify_object
from superset.daos.tag import TagDAO
from superset.tags.models import Tag, TagType
from superset.utils.decorators import transaction

logger = logging.getLogger(__name__)


class UpdateTagCommand(UpdateMixin, BaseCommand):
    def __init__(self, model_id: int, data: dict[str, Any]):
        self._model_id = model_id
        self._properties = data.copy()

    @transaction(on_error=partial(on_tag_error, reraise=TagUpdateFailedError))
    def run(self) -> Model:
        tag, can_change_details, objects_to_tag = self._validate()
        if can_change_details:
            tag.name = self._properties["name"]
        TagDAO.create_tag_relationship(
            objects_to_tag=objects_to_tag,
            tag=tag,
        )
        # A description that is left out is not a change (_changes_details),
        # so it is not written either.
        if can_change_details and "description" in self._properties:
            tag.description = self._properties["description"]
        db.session.add(tag)

        return tag

    def _changes_details(self, tag: Tag) -> bool:
        """Whether the request changes the tag's name or description.

        A description that is left out, and an empty one sent for a tag that
        has none (the API returns null, the form sends an empty string), are
        not changes.
        """
        if self._properties["name"] != tag.name:
            return True
        if "description" not in self._properties:
            return False
        return (self._properties["description"] or "") != (tag.description or "")

    def validate(self) -> None:
        self._validate()

    def _validate(self) -> tuple[Tag, bool, list[Any]]:
        """Return the tag, permission to edit its details, and objects to tag.

        Skip missing and archived objects and those the user cannot modify.
        Leave the command state unchanged.
        """
        exceptions: list[ValidationError] = []
        tag = TagDAO.find_by_id(self._model_id)
        if not tag:
            raise TagNotFoundError()

        # Same rules as DeleteTagsCommand.validate: renaming a tag changes it
        # for every object it is attached to, so system-generated tags
        # (type:*, editor:*, favorited_by:*) cannot be changed here, and a
        # custom tag's name and description can only be changed by an admin
        # or its creator. Anyone else may resubmit them unchanged and edit
        # the tag's associations, which go through the per-object check below
        # (additions) and in TagDAO.create_tag_relationship (removals).
        if tag.type is not None and tag.type != TagType.custom:
            raise TagInvalidError(
                exceptions=[
                    TagUpdateForbiddenValidationError(
                        f"Tag {tag.name} is a system tag and cannot be updated"
                    )
                ]
            )
        can_change_details = current_user_can_change_tag_details(tag)
        if not can_change_details and self._changes_details(tag):
            raise TagInvalidError(
                exceptions=[
                    TagUpdateForbiddenValidationError(
                        f"Access denied to tag {tag.name}"
                    )
                ]
            )

        # Validate object_id
        objects_to_tag: list[Any] = self._properties.get("objects_to_tag", [])
        if objects_to_tag:
            accessible_objects = []
            # Collected into one ValidationError after the loop: the
            # per-field messages are merged with dict.update, so one error per
            # bad value would report only the last.
            invalid_types: list[str] = []
            for obj_type, obj_id in objects_to_tag:
                object_type = to_object_type(obj_type)
                # Validate object type
                if not object_type:
                    invalid_types.append(f"invalid object type {obj_type}")
                    continue
                # Only tag objects the user can access; skip the rest, matching
                # the single-object and bulk-create tag paths. Look up bypassing
                # the access base filter so an inaccessible object reaches the
                # check instead of resolving to None and being written unchecked.
                model = to_object_model(object_type, obj_id, skip_base_filter=True)
                # A missing or archived object has nothing to authorize
                # against, so never start a new association with it. The DAO
                # keeps an archived object's existing association, so a
                # restored object still has its tags, and drops a stale one
                # on a missing id.
                if model is None or not current_user_can_modify_object(model):
                    continue
                accessible_objects.append([obj_type, obj_id])
            objects_to_tag = accessible_objects
            if invalid_types:
                exceptions.append(
                    ValidationError(invalid_types, field_name="objects_to_tag")
                )

        if exceptions:
            raise TagInvalidError(exceptions=exceptions)

        return tag, can_change_details, objects_to_tag
