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

from jinja2.exceptions import TemplateError

from superset import security_manager
from superset.commands.base import BaseCommand, CreateMixin
from superset.commands.tag.exceptions import TagCreateFailedError, TagInvalidError
from superset.commands.tag.utils import to_object_model, to_object_type
from superset.commands.utils import current_user_can_modify_object
from superset.daos.tag import TagDAO
from superset.exceptions import SupersetParseError, SupersetSecurityException
from superset.tags.models import ObjectType, TagType
from superset.utils.decorators import on_error, transaction

logger = logging.getLogger(__name__)


class CreateCustomTagCommand(CreateMixin, BaseCommand):
    def __init__(self, object_type: ObjectType, object_id: int, tags: list[str]):
        self._object_type = object_type
        self._object_id = object_id
        self._tags = tags

    @transaction(on_error=partial(on_error, reraise=TagCreateFailedError))
    def run(self) -> None:
        self.validate()
        object_type = to_object_type(self._object_type)
        if object_type is None:
            raise TagCreateFailedError(f"invalid object type {self._object_type}")

        TagDAO.create_custom_tagged_objects(
            object_type=object_type,
            object_id=self._object_id,
            tag_names=self._tags,
        )

    def validate(self) -> None:
        exceptions = []
        # Validate object_id
        if self._object_id == 0:
            exceptions.append(TagCreateFailedError())
        # Validate object type
        object_type = to_object_type(self._object_type)
        if not object_type:
            exceptions.append(
                TagCreateFailedError(f"invalid object type {self._object_type}")
            )

        # Validate user has access to the target object
        if object_type:
            self._validate_object_access(object_type, self._object_id, exceptions)

        if exceptions:
            raise TagInvalidError(exceptions=exceptions)

    def _validate_object_access(
        self, object_type: ObjectType, object_id: int, exceptions: list[Any]
    ) -> None:
        """Validate that the current user has access to the target object."""
        # Skip base filter so we can distinguish "not found" from "no access"
        target_object = to_object_model(object_type, object_id, skip_base_filter=True)
        if not target_object:
            # The object is missing or archived, so there is nothing to
            # authorize against. Refuse rather than skip the check, so a tag
            # cannot be attached to an object the user may not access.
            exceptions.append(
                TagCreateFailedError(f"Could not find {object_type} {object_id}")
            )
            return

        try:
            if object_type == ObjectType.dashboard:
                security_manager.raise_for_access(dashboard=target_object)
            elif object_type == ObjectType.chart:
                security_manager.raise_for_access(chart=target_object)
            elif object_type == ObjectType.query:
                security_manager.raise_for_access(query=target_object)
            elif object_type == ObjectType.dataset:
                security_manager.raise_for_access(datasource=target_object)
            else:
                exceptions.append(
                    TagCreateFailedError(
                        f"Access validation not supported for {object_type}"
                    )
                )
        except SupersetSecurityException:
            # A routine, expected authorization denial; swallowed silently by
            # design (no logging) and surfaced to the caller as a validation
            # failure rather than an unhandled 500.
            exceptions.append(
                TagCreateFailedError(
                    f"Could not validate access for {object_type} {object_id}"
                )
            )
        except (TemplateError, SupersetParseError) as ex:
            # Authorizing a saved query parses its Jinja-templated SQL to resolve
            # table references. Malformed Jinja (TemplateError) or an
            # unresolvable partition macro (SupersetParseError) is a validation
            # failure, not an unhandled 500 -- but unlike an access denial it is
            # genuinely unexpected, so log it for server-side visibility and
            # preserve the underlying error text instead of discarding it.
            logger.warning(
                "Could not parse query %s while validating tag access: %s",
                object_id,
                str(ex),
            )
            exceptions.append(
                TagCreateFailedError(
                    f"Could not validate access for {object_type} {object_id}: {ex}"
                )
            )


class CreateCustomTagWithRelationshipsCommand(CreateMixin, BaseCommand):
    def __init__(self, data: dict[str, Any], bulk_create: bool = False):
        self._properties = data.copy()
        self._bulk_create = bulk_create

    @transaction(on_error=partial(on_error, reraise=TagCreateFailedError))
    def run(self) -> tuple[set[tuple[str, int]], set[tuple[str, int]]]:
        objects_to_tag, skipped_tagged_objects = self._validate()

        tag_name = self._properties["name"]
        tag = TagDAO.get_by_name(tag_name.strip(), TagType.custom)
        TagDAO.create_tag_relationship(
            objects_to_tag=objects_to_tag,
            tag=tag,
            bulk_create=self._bulk_create,
        )

        tag.description = self._properties.get("description", "")
        return objects_to_tag, skipped_tagged_objects

    def validate(self) -> None:
        self._validate()

    def _validate(self) -> tuple[set[Any], set[tuple[str, int]]]:
        """
        Validate the request and return what it decided.

        Returns the objects to tag and the objects skipped because the current
        user cannot modify them. The command state is left unchanged.
        """
        exceptions = []
        objects_to_tag = set(self._properties.get("objects_to_tag", []))
        skipped_tagged_objects: set[tuple[str, int]] = set()

        for obj_type, obj_id in objects_to_tag:
            object_type = to_object_type(obj_type)

            # Validate object type
            if not object_type:
                exceptions.append(TagInvalidError(f"invalid object type {object_type}"))
                continue

            try:
                # Look the object up bypassing the access base filter, so an
                # object the user cannot access resolves to a model and is
                # checked here. Without skip_base_filter it returns None for an
                # inaccessible object and the tag write would pass through
                # unchecked. Skip objects the user has no access to.
                model = to_object_model(object_type, obj_id, skip_base_filter=True)
                # A missing or archived object has nothing to authorize
                # against, so always skip it, whether or not it already has
                # the tag: reporting it as tagged would reveal an archived
                # object's tags. The DAO keeps an archived object's existing
                # association, so a restored object still has its tags.
                if model is None or not current_user_can_modify_object(model):
                    skipped_tagged_objects.add((obj_type, obj_id))
            except Exception as e:
                exceptions.append(TagInvalidError(str(e)))

        if exceptions:
            raise TagInvalidError(exceptions=exceptions)

        return objects_to_tag - skipped_tagged_objects, skipped_tagged_objects
