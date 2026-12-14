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
through `storage_route`, which serves the shared scope only as far as the
owning extension allows: its manifest's `frontendSharedStorage` sets a cap
and an optional required permission, and each shared entry's own
`frontend_access` (set by the extension's backend, default `none`) narrows
it further. See `superset.extensions.storage.access`.
"""

from __future__ import annotations

import base64
from collections.abc import Callable
from dataclasses import dataclass
from functools import wraps
from typing import Any

from flask import g, request
from flask.wrappers import Response
from flask_appbuilder.api import expose, protect, safe
from superset_core.extensions.storage.access import FRONTEND_ACCESS_LEVELS

from superset import security_manager
from superset.extensions.storage.access import allows, ExtensionStorageAccessDenied
from superset.extensions.storage.codecs import DEFAULT_CODEC, get_codec, SAFE_CODECS
from superset.extensions.storage.ephemeral_dao import (
    ExtensionEphemeralDAO,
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


def _parse_frontend_access(body: dict[str, Any]) -> tuple[str | None, str | None]:
    """Read the optional `frontendAccess` field of a PUT body.

    A REST write can only keep or narrow an entry's access (see
    `superset.extensions.storage.access.access_for_write`), so this only
    checks the value is a known level.

    :returns: (frontend_access, error_message)
    """
    value = body.get("frontendAccess")
    if value is None or value in FRONTEND_ACCESS_LEVELS:
        return value, None
    return None, "'frontendAccess' must be one of: none, read, readwrite"


def _is_shared_request() -> bool:
    """Whether the request asks for the shared (all-users) scope."""
    return request.args.get("shared", "false").lower() == "true"


#: Attribute `storage_route` sets on each route, read by the guard test that
#: checks every route registered on `ExtensionStorageRestApi` is wrapped.
STORAGE_ROUTE_ACCESS_ATTR = "_extension_storage_access"


@dataclass(frozen=True)
class StorageRequest:
    """What `storage_route` resolved for a request."""

    extension_id: str
    shared: bool
    #: The extension's `frontendSharedStorage.access` cap for a shared
    #: request, passed to the DAOs as `frontend_cap`; None for user-scoped
    #: requests, which serve the caller's own entries as before.
    frontend_cap: str | None


def storage_route(write: bool) -> Callable[..., Any]:
    """Resolve and check a storage request before its route runs.

    Every route on `ExtensionStorageRestApi` is wrapped by this, so the
    extension lookup and the shared-scope checks live in one place:

    * the extension must be loaded (404 otherwise);
    * for `?shared=true`, the manifest's `frontendSharedStorage.access` must
      allow the operation, and its `permission`, when declared, must be held
      by the user (403 otherwise).

    The route receives a `StorageRequest` as `storage`, and passes its
    `frontend_cap` to the DAOs, which apply each entry's `frontend_access`.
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
            frontend_cap = None
            if shared:
                config = extension.manifest.frontendSharedStorage
                if not allows(config.access, write):
                    return self.response_403_shared(extension_id, write)
                permission = config.permission
                if permission is not None and not security_manager.can_access(
                    permission.write if write else permission.read,
                    permission.resource,
                ):
                    return self.response(
                        403,
                        message=(
                            f"Shared storage of extension '{extension_id}' "
                            "requires a permission the current user does not "
                            "have."
                        ),
                    )
                frontend_cap = config.access

            kwargs["storage"] = StorageRequest(extension_id, shared, frontend_cap)
            return func(self, publisher, name, *args, **kwargs)

        setattr(wrapper, STORAGE_ROUTE_ACCESS_ATTR, "write" if write else "read")
        return wrapper

    return decorator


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

    def response_403_shared(self, extension_id: str, write: bool) -> Response:
        """403 for a shared-scope request the extension's manifest does not
        expose over REST."""
        action = "write to" if write else "read"
        return self.response(
            403,
            message=(
                f"Extension '{extension_id}' does not allow the REST API to "
                f"{action} its shared storage. Set "
                "`frontendSharedStorage.access` in its extension.json, or use "
                "the shared accessors from its backend."
            ),
        )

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
            403:
              description: Shared scope requested, and the extension
                manifest does not allow this operation over the REST API
                (see `frontendSharedStorage`), or the user lacks the
                permission it requires
            404:
              description: Extension not found
        """
        extension_id = storage.extension_id
        shared = storage.shared

        raw = ExtensionEphemeralDAO.get_raw(
            extension_id, key, shared=shared, frontend_cap=storage.frontend_cap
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
                      enum: [none, read, readwrite]
                      description: For shared entries, how much of the entry
                        the REST API serves afterwards. Can keep or narrow
                        the current level, never widen it; defaults to the
                        current level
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
              description: Shared scope requested, and the extension
                manifest does not allow this operation over the REST API
                (see `frontendSharedStorage`), the user lacks the permission
                it requires, or the entry does not allow writes over the
                REST API
            404:
              description: Extension not found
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

        frontend_access, error = _parse_frontend_access(body)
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
                frontend_cap=storage.frontend_cap,
            )
        except (ExtensionEphemeralTTLInvalid, ExtensionEphemeralValueTooLarge) as ex:
            return self.response_400(ex.message)
        except ExtensionStorageAccessDenied as ex:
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
              description: Shared scope requested, and the extension
                manifest does not allow this operation over the REST API
                (see `frontendSharedStorage`), the user lacks the permission
                it requires, or the entry does not allow writes over the
                REST API
            404:
              description: Extension not found
        """
        extension_id = storage.extension_id
        shared = storage.shared

        try:
            ExtensionEphemeralDAO.delete(
                extension_id, key, shared=shared, frontend_cap=storage.frontend_cap
            )
        except ExtensionStorageAccessDenied as ex:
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
            403:
              description: Shared scope requested, and the extension
                manifest does not allow this operation over the REST API
                (see `frontendSharedStorage`), or the user lacks the
                permission it requires
            404:
              description: Extension not found
        """
        extension_id = storage.extension_id
        shared = storage.shared

        user_fk = None if shared else g.user.id
        resource_type = request.args.get("resource_type")
        resource_uuid = request.args.get("resource_uuid")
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
                frontend_cap=storage.frontend_cap,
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
            403:
              description: Shared scope requested, and the extension
                manifest does not allow this operation over the REST API
                (see `frontendSharedStorage`), or the user lacks the
                permission it requires
            404:
              description: Extension not found
        """
        extension_id = storage.extension_id
        shared = storage.shared

        user_fk = None if shared else g.user.id
        entry = ExtensionStorageDAO.get(
            extension_id, key, user_fk=user_fk, frontend_cap=storage.frontend_cap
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
                      enum: [none, read, readwrite]
                      description: For shared entries, how much of the entry
                        the REST API serves afterwards. Can keep or narrow
                        the current level, never widen it; defaults to the
                        current level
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
              description: Shared scope requested, and the extension
                manifest does not allow this operation over the REST API
                (see `frontendSharedStorage`), the user lacks the permission
                it requires, or the entry does not allow writes over the
                REST API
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
        frontend_access, error = _parse_frontend_access(body)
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
                frontend_cap=storage.frontend_cap,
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
              description: Shared scope requested, and the extension
                manifest does not allow this operation over the REST API
                (see `frontendSharedStorage`), the user lacks the permission
                it requires, or the entry does not allow writes over the
                REST API
            404:
              description: Extension not found
        """
        extension_id = storage.extension_id
        shared = storage.shared

        user_fk = None if shared else g.user.id
        try:
            ExtensionStorageDAO.delete_by_key(
                extension_id, key, user_fk=user_fk, frontend_cap=storage.frontend_cap
            )
        except ExtensionStorageAccessDenied as ex:
            return self.response(ex.status, message=ex.message)

        return self.response(200, message="Value deleted successfully")
