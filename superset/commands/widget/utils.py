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
from typing import Any, Optional

from marshmallow import ValidationError

from superset.canvas.definition.ops import entity_props, WidgetContentError
from superset.widgets.models import Widget


def validate_props(
    properties: dict[str, Any],
    exceptions: list[ValidationError],
    model: Optional[Widget] = None,
) -> None:
    """
    Check a widget payload's ``props`` as a canvas would and upgrade them to the
    widget type's current schema version, writing ``props`` and
    ``schema_version`` back into ``properties``. A rejection is appended to
    ``exceptions``.

    ``model`` is the saved widget when updating: its type is used, ``props`` and
    ``schema_version`` missing from the payload fall back to its values, and a
    payload that carries neither is left as is.
    """
    if model is None:
        widget_type = properties.get("widget_type", "")
        props = properties.get("props") or {}
        version = properties.get("schema_version")
        previous = None
        previous_version = None
    else:
        if "props" not in properties and "schema_version" not in properties:
            return
        widget_type = model.widget_type
        props = properties.get("props", model.props) or {}
        version = properties.get("schema_version", model.schema_version)
        previous = model.props
        previous_version = model.schema_version

    try:
        props, version = entity_props(
            widget_type,
            props,
            version,
            previous=previous,
            previous_version=previous_version,
        )
    except WidgetContentError as ex:
        exceptions.append(ValidationError(ex.messages, field_name=ex.field_name))
        return
    properties["props"] = props
    properties["schema_version"] = version
