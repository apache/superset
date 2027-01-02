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
REST API for extension storage.

Provides HTTP endpoints for frontend extensions to access server-side
ephemeral storage without direct backend code.

All operations are user-scoped by default. Use `?shared=true` query param
to access shared state visible to all users. The extension id in these routes
comes from the URL rather than from the extension itself, so every route goes
through `storage_route`, and on the shared scope the DAOs serve only what
each entry's own `frontend_access` allows (set by the extension's backend,
default `none`). See `superset.extensions.storage.access`.
"""

from __future__ import annotations

import base64
from collections.abc import Callable
from dataclasses import dataclass
from functools import wraps
from typing import Any

from flask import g, make_response, request
from flask.wrappers import Response
from flask_appbuilder.api import expose, protect, safe
from superset_core.extensions.storage.access import FRONTEND_ACCESS_LEVELS

from superset import db, security_manager
from superset.exceptions import (
    AcquireDistributedLockFailedException,
    SupersetSecurityException,
)
from superset.extensions.storage.access import ExtensionStorageAccessDenied
from superset.extensions.storage.codecs import DEFAULT_CODEC, get_codec, SAFE_CODECS
from superset.extensions.storage.ephemeral_dao import (
    ExtensionEphemeralDAO,
    ExtensionEphemeralKeyLimitInvalid,
    ExtensionEphemeralKeyLimitReached,
    ExtensionEphemeralTTLInvalid,
    ExtensionEphemeralValueTooLarge,
)
from superset.extensions.storage.persistent_dao import (
    ExtensionStorageDAO,
    ExtensionStorageKeyTooLong,
    ExtensionStorageListPayloadTooLarge,
    ExtensionStorageQuotaExceeded,
    ExtensionStorageValueTooLarge,
)
from superset.extensions.storage.utils import get_extension_or_404, parse_ttl
from superset.key_value.exceptions import KeyValueCodecEncodeException
from superset.utils.core import get_user_id
from superset.utils.decorators import transaction
from superset.views.base_api import BaseSupersetApi


def _decoded_result_for_wire(decoded: Any) -> tuple[Any, bool]:
    """Convert a codec-decoded value into its JSON wire representation.

    JSON has no byte type, so a raw `bytes` value is base64-encoded to a
    string for the response and flagged as such; every other value is
    already JSON-representable as-is. Checked on the decoded value's
    actual type, not the codec's name, so this keeps working for a codec
    this module didn't define.

    :returns: (wire_value, is_binary)
    """
    if isinstance(decoded, bytes):
        return base64.b64encode(decoded).decode("ascii"), True
    return decoded, False


def _wire_value_for_request(value: Any, is_binary: bool) -> Any:
    """Convert a request body's JSON `value` into a codec's input type.

    `is_binary` is an explicit flag from the caller: JSON has no byte
    type, so there is no way to tell, from the JSON `value` alone,
    whether it is a base64 string that must be decoded to bytes before
    being handed to the codec's `encode`, or a literal value to pass
    through as-is. Only the caller knows which it sent.

    :raises ValueError: if `is_binary` is set and `value` is not a valid
        base64 string.
    """
    if is_binary:
        return base64.b64decode(value, validate=True)
    return value


#: Levels a REST write may ask for; `"none"` is set only by the backend.
REST_FRONTEND_ACCESS_LEVELS = tuple(
    level for level in FRONTEND_ACCESS_LEVELS if level != "none"
)


def _parse_frontend_access(
    body: dict[str, Any], shared: bool
) -> tuple[str | None, str | None]:
    """Read the optional `frontendAccess` field of a PUT body.

    A REST write can only keep or narrow an entry's access (see
    `superset.extensions.storage.access.access_for_write`), so this only
    checks the value is a level REST may set. `"none"` is refused: an entry
    stored with it could no longer be read or removed over REST, so only the
    extension's backend sets it. User-scoped entries carry no frontend
    access, so the field is ignored there.

    :returns: (frontend_access, error_message)
    """
    if not shared:
        return None, None
    value = body.get("frontendAccess")
    if value is None or value in REST_FRONTEND_ACCESS_LEVELS:
        return value, None
    return None, "'frontendAccess' must be one of: read, readwrite"


def _is_shared_request() -> bool:
    """Whether the request asks for the shared (all-users) scope."""
    return request.args.get("shared", "false").lower() == "true"


#: Seconds a client is asked to wait after a 503 from `_busy_as_503`.
BUSY_RETRY_AFTER_SECONDS = 2


def _busy_as_503(func: Callable[..., Response]) -> Callable[..., Response]:
    """Answer a write whose storage lock stayed held through every retry
    with a 503 that carries `Retry-After`."""

    @wraps(func)
    def wrapper(self: BaseSupersetApi, *args: Any, **kwargs: Any) -> Response:
        try:
            return func(self, *args, **kwargs)
        except AcquireDistributedLockFailedException:
            response = make_response(
                self.response(503, message="Storage is busy; try again shortly.")
            )
            response.headers["Retry-After"] = str(BUSY_RETRY_AFTER_SECONDS)
            return response

    return wrapper


#: Attribute `storage_route` sets on each route, read by the guard test that
#: checks every route registered on `ExtensionStorageRestApi` is wrapped.
STORAGE_ROUTE_ACCESS_ATTR = "_extension_storage_access"


@dataclass(frozen=True)
class StorageRequest:
    """What `storage_route` resolved for a request."""

    extension_id: str
    shared: bool

    @property
    def from_rest(self) -> bool:
        """Passed to the DAOs, which then apply each shared entry's
        `frontend_access`; user-scoped requests serve the caller's own
        entries as before."""
        return self.shared


def storage_route(write: bool) -> Callable[..., Any]:
    """Resolve and check a storage request before its route runs.

    Every route on `ExtensionStorageRestApi` is wrapped by this, so the
    extension lookup and the scope resolution live in one place: the
    extension must be loaded (404 otherwise).

    The route receives a `StorageRequest` as `storage`, and passes its
    `from_rest` to the DAOs, which apply each shared entry's
    `frontend_access`.
    """

    def decorator(func: Callable[..., Response]) -> Callable[..., Response]:
        @wraps(func)
        def wrapper(
            self: ExtensionStorageRestApi,
            publisher: str,
            name: str,
            *args: Any,
            **kwargs: Any,
        ) -> Response:
            extension_id = f"{publisher}.{name}"
            extension = get_extension_or_404(extension_id)
            if not extension:
                return self.response_404("Extension not found")

            shared = _is_shared_request()
            # A write of any kind, and any user-scoped (non-shared) request,
            # is tied to one signed-in user: a user-scoped route reads and
            # writes rows keyed by that user's id. A caller with no stable
            # user id (an embedded guest, an anonymous principal) has none to
            # scope by and may not change stored state, so answer those here
            # with 403 rather than let a user-scoped handler dereference a
            # missing id.
            if (write or not shared) and get_user_id() is None:
                return self.response(
                    403, message="A signed-in user is required for this request."
                )

            kwargs["storage"] = StorageRequest(extension_id, shared)
            return func(self, publisher, name, *args, **kwargs)

        # `write` is both read above (a caller with no user id may not write)
        # and set here as a marker the guard test in
        # tests/unit_tests/extensions/test_api_registration.py reads to check
        # that every route is wrapped and marked as it should be.
        setattr(wrapper, STORAGE_ROUTE_ACCESS_ATTR, "write" if write else "read")
        return wrapper

    return decorator


#: REST `resource_type` values a shared listing can authorize, mapped to the
#: model whose row carries the referenced object and the
#: `raise_for_access` keyword that gates reading it. A type absent here cannot
#: be authorized, so a shared listing scoped to it is refused.
_RESOURCE_READ_CHECKS: dict[str, tuple[str, str]] = {
    "dashboard": ("superset.models.dashboard:Dashboard", "dashboard"),
    "chart": ("superset.models.slice:Slice", "chart"),
    "dataset": ("superset.connectors.sqla.models:SqlaTable", "datasource"),
}


def _caller_may_read_resource(
    resource_type: str | None, resource_uuid: str | None
) -> bool:
    """Whether the caller may read the object a shared listing is scoped to.

    Returns False for an unknown resource type, a missing or malformed
    reference, an object that does not resolve, or one the caller may not
    read, so a shared resource-scoped listing never serves entries attached
    to an object outside the caller's reach. Built-in types are resolved by
    uuid and checked with `security_manager.raise_for_access`; the raw model
    is queried directly rather than through a DAO, whose base filter would
    quietly admit rows the read check is meant to gate.
    """
    import importlib
    import uuid as uuid_module

    check = _RESOURCE_READ_CHECKS.get(resource_type or "")
    if check is None or not resource_uuid:
        return False
    target, access_kwarg = check
    module_name, class_name = target.split(":")
    model = getattr(importlib.import_module(module_name), class_name)
    try:
        parsed_uuid = uuid_module.UUID(resource_uuid)
    except (ValueError, TypeError):
        return False
    obj = db.session.query(model).filter(model.uuid == parsed_uuid).one_or_none()
    if obj is None:
        return False
    try:
        security_manager.raise_for_access(**{access_kwarg: obj})
    except SupersetSecurityException:
        return False
    return True


class ExtensionStorageRestApi(BaseSupersetApi):
    """REST API for extension ephemeral (Tier 2) and persistent (Tier 3) storage.

    Docstring descriptions below use backticks rather than double quotes: FAB
    re-parses each operation's parsed YAML through ``str(dict)``, and a value
    that mixes ``'`` and ``"`` comes back with escapes YAML rejects, which
    breaks ``/api/v1/_openapi`` and ``superset update-api-docs``.
    """

    allow_browser_login = True
    route_base = "/api/v1/extensions"

    def response(self, status_code: int, **kwargs: Any) -> Response:
        """Helper method to create JSON responses.

        Stored values are scoped to the requesting user, so responses are
        marked non-cacheable.
        """
        from flask import jsonify

        response = jsonify(kwargs)
        response.cache_control.no_store = True
        return response, status_code

    def response_404(self, message: str = "Not found") -> Response:
        """Helper method to create 404 responses."""
        from flask import jsonify

        return jsonify({"message": message}), 404

    def response_400(self, message: str) -> Response:
        """Helper method to create 400 responses."""
        from flask import jsonify

        return jsonify({"message": message}), 400

    @protect()
    @safe
    @expose("/<publisher>/<name>/storage/ephemeral/<key>", methods=("GET",))
    @storage_route(write=False)
    def get_ephemeral(
        self,
        publisher: str,
        name: str,
        key: str,
        storage: StorageRequest,
        **kwargs: Any,
    ) -> Response:
        """Get a value from ephemeral state.
        ---
        get:
          summary: Get a value from ephemeral state
          parameters:
          - in: path
            name: publisher
            schema:
              type: string
            required: true
            description: Extension publisher
          - in: path
            name: name
            schema:
              type: string
            required: true
            description: Extension name
          - in: path
            name: key
            schema:
              type: string
            required: true
            description: Storage key
          - in: query
            name: shared
            schema:
              type: boolean
            required: false
            description: If true, read from shared state visible to all users
          responses:
            200:
              description: Value retrieved successfully
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      result:
                        description: The stored value. When 'isBinary' is
                          true, this is a base64 string that must be
                          decoded to get the actual value.
                      codec:
                        type: string
                        description: Name of the codec 'result' was encoded
                          with, e.g. `json` (default) or `binary`
                      isBinary:
                        type: boolean
                        description: Whether the stored value is binary
                          data
            400:
              description: Value was stored with a codec unavailable over the API
            404:
              description: Extension not found
        """
        extension_id = storage.extension_id
        shared = storage.shared

        raw = ExtensionEphemeralDAO.get_raw(
            extension_id, key, shared=shared, from_rest=storage.from_rest
        )
        if raw is None:
            return self.response(200, result=None)
        value, codec = raw
        if codec not in SAFE_CODECS:
            return self.response_400(
                f"Value was stored with codec '{codec}', which cannot be "
                "read over the REST API."
            )

        result, is_binary = _decoded_result_for_wire(get_codec(codec).decode(value))
        return self.response(200, result=result, codec=codec, isBinary=is_binary)

    @protect()
    @safe
    @expose("/<publisher>/<name>/storage/ephemeral/<key>", methods=("PUT",))
    @storage_route(write=True)
    @_busy_as_503
    def set_ephemeral(
        self,
        publisher: str,
        name: str,
        key: str,
        storage: StorageRequest,
        **kwargs: Any,
    ) -> Response:
        """Set a value in ephemeral state.
        ---
        put:
          summary: Set a value in ephemeral state
          parameters:
          - in: path
            name: publisher
            schema:
              type: string
            required: true
            description: Extension publisher
          - in: path
            name: name
            schema:
              type: string
            required: true
            description: Extension name
          - in: path
            name: key
            schema:
              type: string
            required: true
            description: Storage key
          - in: query
            name: shared
            schema:
              type: boolean
            required: false
            description: If true, store as shared state visible to all users
          requestBody:
            required: true
            content:
              application/json:
                schema:
                  type: object
                  required:
                    - value
                    - ttl
                  properties:
                    value:
                      description: The value to store (must not exceed
                        MAX_VALUE_SIZE bytes once encoded with 'codec').
                        When 'isBinary' is true, this must be a base64
                        string, decoded before being handed to 'codec'.
                    codec:
                      type: string
                      description: Name of the codec used to encode 'value',
                        e.g. `json` (default). Must be one of the codecs
                        allowed over the REST API.
                    isBinary:
                      type: boolean
                      description: Whether 'value' is binary data
                    frontendAccess:
                      type: string
                      enum: [read, readwrite]
                      description: For shared entries, how much of the entry
                        the REST API serves afterwards. Can keep or narrow
                        the current level, never widen it; defaults to the
                        current level. Ignored for user-scoped entries
                    ttl:
                      type: integer
                      description: Time-to-live in seconds (must be a positive
                        integer not exceeding MAX_TTL)
          responses:
            200:
              description: Value stored successfully
            400:
              description: Invalid request body, or codec not allowed over the API
            403:
              description: Shared scope requested, and the entry's
                `frontend_access` allows reads but not writes over the REST
                API
            404:
              description: Extension not found
            413:
              description: Shared scope requested for a key that doesn't
                exist yet, and the extension already holds
                MAX_REST_SHARED_KEYS shared keys created over the REST API
            503:
              description: Another write held the storage lock until the
                request gave up
              headers:
                Retry-After:
                  description: Seconds to wait before trying again
                  schema:
                    type: integer
        """
        extension_id = storage.extension_id
        shared = storage.shared

        body = request.get_json(silent=True) or {}
        if not isinstance(body, dict):
            return self.response_400("Request body must be a JSON object")
        if "value" not in body:
            return self.response_400("Request body must contain 'value' field")

        codec = body.get("codec", DEFAULT_CODEC)
        if not isinstance(codec, str) or codec not in SAFE_CODECS:
            return self.response_400(
                f"Codec '{codec}' is not allowed over the REST API."
            )

        is_binary = bool(body.get("isBinary", False))
        try:
            value = _wire_value_for_request(body["value"], is_binary)
        except (ValueError, TypeError):
            return self.response_400(
                "Value must be a valid base64 string when 'isBinary' is true."
            )
        ttl, error = parse_ttl(body)
        if error:
            return self.response_400(error)

        frontend_access, error = _parse_frontend_access(body, shared)
        if error:
            return self.response_400(error)

        try:
            ExtensionEphemeralDAO.set(
                extension_id,
                key,
                value,
                ttl,
                codec=codec,
                shared=shared,
                frontend_access=frontend_access,
                from_rest=storage.from_rest,
            )
        except (ExtensionEphemeralTTLInvalid, ExtensionEphemeralValueTooLarge) as ex:
            return self.response_400(ex.message)
        except (
            ExtensionStorageAccessDenied,
            ExtensionEphemeralKeyLimitReached,
            ExtensionEphemeralKeyLimitInvalid,
        ) as ex:
            return self.response(ex.status, message=ex.message)
        except (KeyValueCodecEncodeException, TypeError, ValueError):
            return self.response_400(
                f"Value could not be encoded with codec '{codec}'."
            )

        return self.response(200, message="Value stored successfully")

    @protect()
    @safe
    @expose("/<publisher>/<name>/storage/ephemeral/<key>", methods=("DELETE",))
    @storage_route(write=True)
    @_busy_as_503
    def delete_ephemeral(
        self,
        publisher: str,
        name: str,
        key: str,
        storage: StorageRequest,
        **kwargs: Any,
    ) -> Response:
        """Delete a value from ephemeral state.
        ---
        delete:
          summary: Delete a value from ephemeral state
          parameters:
          - in: path
            name: publisher
            schema:
              type: string
            required: true
            description: Extension publisher
          - in: path
            name: name
            schema:
              type: string
            required: true
            description: Extension name
          - in: path
            name: key
            schema:
              type: string
            required: true
            description: Storage key
          - in: query
            name: shared
            schema:
              type: boolean
            required: false
            description: If true, delete from shared state
          responses:
            200:
              description: Value deleted successfully
            403:
              description: Shared scope requested, and the entry's
                `frontend_access` allows reads but not writes over the REST
                API
            404:
              description: Extension not found
            503:
              description: Another write held the storage lock until the
                request gave up
              headers:
                Retry-After:
                  description: Seconds to wait before trying again
                  schema:
                    type: integer
        """
        extension_id = storage.extension_id
        shared = storage.shared

        try:
            ExtensionEphemeralDAO.delete(
                extension_id, key, shared=shared, from_rest=storage.from_rest
            )
        except (ExtensionStorageAccessDenied, ExtensionEphemeralKeyLimitInvalid) as ex:
            return self.response(ex.status, message=ex.message)

        return self.response(200, message="Value deleted successfully")

    @protect()
    @safe
    @expose("/<publisher>/<name>/storage/persistent", methods=("GET",))
    @storage_route(write=False)
    def list_persistent(
        self, publisher: str, name: str, storage: StorageRequest, **kwargs: Any
    ) -> Response:
        """List entries in persistent state.
        ---
        get:
          summary: List entries in persistent state
          parameters:
          - in: path
            name: publisher
            schema:
              type: string
            required: true
            description: Extension publisher
          - in: path
            name: name
            schema:
              type: string
            required: true
            description: Extension name
          - in: query
            name: shared
            schema:
              type: boolean
            required: false
            description: If true, list shared state visible to all users
          - in: query
            name: resource_type
            schema:
              type: string
            required: false
            description: Filter by resource type
          - in: query
            name: resource_uuid
            schema:
              type: string
            required: false
            description: Filter by resource UUID (requires resource_type)
          - in: query
            name: page
            schema:
              type: integer
            required: false
            description: Zero-indexed page number. Defaults to 0.
          - in: query
            name: page_size
            schema:
              type: integer
            required: false
            description: Number of entries per page. Defaults to 10. There
              is no fixed ceiling, but a page whose combined value size
              exceeds MAX_LIST_PAYLOAD_SIZE is rejected — reduce page_size
              and retry if that happens.
          responses:
            200:
              description: Entries retrieved successfully
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      result:
                        type: array
                        items:
                          type: object
                          properties:
                            key:
                              type: string
                            value:
                              description: The stored value, or null if its
                                codec cannot be read over the REST API.
                                When 'isBinary' is true, this is a base64
                                string that must be decoded to get the
                                actual value.
                            codec:
                              type: string
                            isBinary:
                              type: boolean
                              description: Whether the stored value is
                                binary data
                      count:
                        type: integer
                        description: Total number of entries matching the
                          given scope/filters, across all pages
            400:
              description: The requested page's combined value size exceeds
                MAX_LIST_PAYLOAD_SIZE
            404:
              description: Extension not found
        """
        extension_id = storage.extension_id
        shared = storage.shared

        user_fk = None if shared else g.user.id
        resource_type = request.args.get("resource_type")
        resource_uuid = request.args.get("resource_uuid")
        # A shared listing scoped to a resource is served only to callers who
        # may read that resource. User-scoped listings already match the
        # caller's own rows, so the extra check applies to the shared scope.
        if (
            shared
            and (resource_type is not None or resource_uuid is not None)
            and not _caller_may_read_resource(resource_type, resource_uuid)
        ):
            return self.response(
                403, message="You do not have access to the requested resource."
            )
        try:
            page = int(request.args.get("page", 0))
            page_size = int(request.args.get("page_size", 10))
        except (TypeError, ValueError):
            return self.response_400("'page' and 'page_size' must be integers")

        try:
            entries, count = ExtensionStorageDAO.list_entries(
                extension_id,
                user_fk=user_fk,
                resource_type=resource_type,
                resource_uuid=resource_uuid,
                page=page,
                page_size=page_size,
                from_rest=storage.from_rest,
            )
        except ExtensionStorageListPayloadTooLarge as ex:
            return self.response(ex.status, message=ex.message)

        result = []
        for entry in entries:
            value: Any = None
            is_binary = False
            if entry.codec in SAFE_CODECS and entry.value is not None:
                decoded = get_codec(entry.codec).decode(entry.value)
                value, is_binary = _decoded_result_for_wire(decoded)
            result.append(
                {
                    "key": entry.key,
                    "value": value,
                    "codec": entry.codec,
                    "isBinary": is_binary,
                }
            )

        return self.response(200, result=result, count=count)

    @protect()
    @safe
    @expose("/<publisher>/<name>/storage/persistent/<key>", methods=("GET",))
    @storage_route(write=False)
    def get_persistent(
        self,
        publisher: str,
        name: str,
        key: str,
        storage: StorageRequest,
        **kwargs: Any,
    ) -> Response:
        """Get a value from persistent state.
        ---
        get:
          summary: Get a value from persistent state
          parameters:
          - in: path
            name: publisher
            schema:
              type: string
            required: true
            description: Extension publisher
          - in: path
            name: name
            schema:
              type: string
            required: true
            description: Extension name
          - in: path
            name: key
            schema:
              type: string
            required: true
            description: Storage key
          - in: query
            name: shared
            schema:
              type: boolean
            required: false
            description: If true, read from shared state visible to all users
          responses:
            200:
              description: Value retrieved successfully
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      result:
                        description: The stored value. When 'isBinary' is
                          true, this is a base64 string that must be
                          decoded to get the actual value.
                      codec:
                        type: string
                        description: Name of the codec 'result' was encoded
                          with, e.g. `json` (default) or `binary`
                      isBinary:
                        type: boolean
                        description: Whether the stored value is binary
                          data
            400:
              description: Value was stored with a codec unavailable over the API
            404:
              description: Extension not found
        """
        extension_id = storage.extension_id
        shared = storage.shared

        user_fk = None if shared else g.user.id
        entry = ExtensionStorageDAO.get(
            extension_id, key, user_fk=user_fk, from_rest=storage.from_rest
        )
        if entry is None:
            return self.response(200, result=None)
        if entry.codec not in SAFE_CODECS:
            return self.response_400(
                f"Value was stored with codec '{entry.codec}', which cannot be "
                "read over the REST API."
            )

        decoded = ExtensionStorageDAO.decode_entry(entry)
        result, is_binary = _decoded_result_for_wire(decoded)

        return self.response(200, result=result, codec=entry.codec, isBinary=is_binary)

    @protect()
    @safe
    @expose("/<publisher>/<name>/storage/persistent/<key>", methods=("PUT",))
    @storage_route(write=True)
    @transaction()
    def set_persistent(
        self,
        publisher: str,
        name: str,
        key: str,
        storage: StorageRequest,
        **kwargs: Any,
    ) -> Response:
        """Set a value in persistent state.
        ---
        put:
          summary: Set a value in persistent state
          parameters:
          - in: path
            name: publisher
            schema:
              type: string
            required: true
            description: Extension publisher
          - in: path
            name: name
            schema:
              type: string
            required: true
            description: Extension name
          - in: path
            name: key
            schema:
              type: string
            required: true
            description: Storage key
          - in: query
            name: shared
            schema:
              type: boolean
            required: false
            description: If true, store as shared state visible to all users
          requestBody:
            required: true
            content:
              application/json:
                schema:
                  type: object
                  required:
                    - value
                  properties:
                    value:
                      description: The value to store. When 'isBinary' is
                        true, this must be a base64 string, decoded
                        before being handed to 'codec'.
                    codec:
                      type: string
                      description: Name of the codec used to encode 'value',
                        e.g. `json` (default). Must be one of the codecs
                        allowed over the REST API.
                    isBinary:
                      type: boolean
                      description: Whether 'value' is binary data
                    frontendAccess:
                      type: string
                      enum: [read, readwrite]
                      description: For shared entries, how much of the entry
                        the REST API serves afterwards. Can keep or narrow
                        the current level, never widen it; defaults to the
                        current level. Ignored for user-scoped entries
                    encrypt:
                      type: boolean
                      description: If true, the value is encrypted at rest
          responses:
            200:
              description: Value stored successfully
            400:
              description: Invalid request body, codec not allowed over the
                API, or value exceeds MAX_VALUE_SIZE
            403:
              description: Shared scope requested, and the entry's
                `frontend_access` allows reads but not writes over the REST
                API
            404:
              description: Extension not found
            413:
              description: Extension persistent storage quota exceeded
        """
        extension_id = storage.extension_id
        shared = storage.shared

        body = request.get_json(silent=True) or {}
        if not isinstance(body, dict):
            return self.response_400("Request body must be a JSON object")
        if "value" not in body:
            return self.response_400("Request body must contain 'value' field")

        codec = body.get("codec", DEFAULT_CODEC)
        if not isinstance(codec, str) or codec not in SAFE_CODECS:
            return self.response_400(
                f"Codec '{codec}' is not allowed over the REST API."
            )

        is_binary = bool(body.get("isBinary", False))
        encrypt = bool(body.get("encrypt", False))
        user_fk = None if shared else g.user.id
        try:
            wire_value = _wire_value_for_request(body["value"], is_binary)
        except (ValueError, TypeError):
            return self.response_400(
                "Value must be a valid base64 string when 'isBinary' is true."
            )
        try:
            value_bytes = get_codec(codec).encode(wire_value)
        except (KeyValueCodecEncodeException, TypeError, ValueError):
            return self.response_400(
                f"Value could not be encoded with codec '{codec}'."
            )
        frontend_access, error = _parse_frontend_access(body, shared)
        if error:
            return self.response_400(error)
        try:
            ExtensionStorageDAO.set(
                extension_id,
                key,
                value_bytes,
                codec=codec,
                user_fk=user_fk,
                encrypt=encrypt,
                frontend_access=frontend_access,
                from_rest=storage.from_rest,
            )
        except (
            ExtensionStorageAccessDenied,
            ExtensionStorageKeyTooLong,
            ExtensionStorageQuotaExceeded,
            ExtensionStorageValueTooLarge,
        ) as ex:
            return self.response(ex.status, message=ex.message)

        return self.response(200, message="Value stored successfully")

    @protect()
    @safe
    @expose("/<publisher>/<name>/storage/persistent/<key>", methods=("DELETE",))
    @storage_route(write=True)
    @transaction()
    def delete_persistent(
        self,
        publisher: str,
        name: str,
        key: str,
        storage: StorageRequest,
        **kwargs: Any,
    ) -> Response:
        """Delete a value from persistent state.
        ---
        delete:
          summary: Delete a value from persistent state
          parameters:
          - in: path
            name: publisher
            schema:
              type: string
            required: true
            description: Extension publisher
          - in: path
            name: name
            schema:
              type: string
            required: true
            description: Extension name
          - in: path
            name: key
            schema:
              type: string
            required: true
            description: Storage key
          - in: query
            name: shared
            schema:
              type: boolean
            required: false
            description: If true, delete from shared state
          responses:
            200:
              description: Value deleted successfully
            403:
              description: Shared scope requested, and the entry's
                `frontend_access` allows reads but not writes over the REST
                API
            404:
              description: Extension not found
        """
        extension_id = storage.extension_id
        shared = storage.shared

        user_fk = None if shared else g.user.id
        try:
            ExtensionStorageDAO.delete_by_key(
                extension_id, key, user_fk=user_fk, from_rest=storage.from_rest
            )
        except ExtensionStorageAccessDenied as ex:
            return self.response(ex.status, message=ex.message)

        return self.response(200, message="Value deleted successfully")
