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

import functools
import inspect
import logging
import re
import textwrap
import uuid
from abc import ABC, abstractmethod
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import Any, Callable, cast, Literal

import marshmallow
from flask import g, has_request_context, request
from flask_appbuilder.const import API_URI_RIS_KEY
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.exc import SQLAlchemyError

from superset.constants import SKIP_VISIBILITY_FILTER_CLASSES
from superset.extensions import stats_logger_manager
from superset.utils import json
from superset.utils.core import get_user_id, LoggerLevel, to_int

logger = logging.getLogger(__name__)

# The ``logs`` table has an integer column for the dashboard, chart or canvas a
# request touched. This maps the model behind a REST API's ``datamodel`` to that
# column so every route on the matching API populates it without per-endpoint
# plumbing.
LOG_OBJECT_ID_COLUMNS: dict[str, str] = {
    "Dashboard": "dashboard_id",
    "Slice": "slice_id",
    "Canvas": "canvas_id",
}

# ``dashboard_id`` and ``slice_id`` are named parameters of
# ``AbstractEventLogger.log``, and ``slice_id`` can also be read out of
# ``form_data``, so both are resolved by hand below. Every other column in
# ``LOG_OBJECT_ID_COLUMNS`` is derived generically and travels to ``log()`` as a
# keyword argument, which keeps the abstract signature -- and so every
# downstream logger -- unchanged as columns are added.
LOG_NAMED_OBJECT_ID_COLUMNS: frozenset[str] = frozenset({"dashboard_id", "slice_id"})

# Route parameters that identify the single object a REST API route acts on.
OBJECT_ID_VIEW_ARGS: tuple[str, ...] = (
    "pk",
    "id_or_slug",
    "id_or_uuid",
    "uuid",
    "uuid_str",
)


def _resolve_object_id(model: Any, identifier: Any) -> int | None:
    """
    Turn a route identifier (id, UUID or slug) into the model's integer id.

    Slugs and UUIDs are looked up bypassing the soft-delete visibility filter so
    that restore and purge routes can still identify the archived row they act
    on. Lookup failures never propagate: an unlogged id must not fail a request.
    """
    # pylint: disable=import-outside-toplevel
    from superset import db

    try:
        return int(identifier)
    except (TypeError, ValueError):
        pass

    try:
        criterion = model.uuid == uuid.UUID(str(identifier))
    except ValueError:
        if not hasattr(model, "slug"):
            return None
        criterion = model.slug == str(identifier)

    try:
        return (
            db.session.query(model.id)
            .filter(criterion)
            .execution_options(**{SKIP_VISIBILITY_FILTER_CLASSES: {model}})
            .scalar()
        )
    except SQLAlchemyError:
        logger.debug(
            "Could not resolve %s %r for event logging", model.__name__, identifier
        )
        return None


def get_object_ids_from_view_args(
    view: Any, view_args: dict[str, Any]
) -> dict[str, Any]:
    """
    Derive the object-id log field (``dashboard_id``, ``slice_id``,
    ``canvas_id``) for a REST API route.

    ``view`` is the API instance the logged route was called on and
    ``view_args`` are the keyword arguments Flask passed to it. The result is
    empty unless the API is backed by a model that ``logs`` has a column for.

    A single-object route (``/<pk>``, ``/<id_or_slug>``, ``/<uuid>``, ...)
    yields e.g. ``{"dashboard_id": 42}``. A bulk route identified by a rison
    list of ids yields ``{"dashboard_ids": [...]}`` for the JSON payload
    instead, since the integer column can only hold one id.
    """
    model = getattr(getattr(view, "datamodel", None), "obj", None)
    column = LOG_OBJECT_ID_COLUMNS.get(getattr(model, "__name__", ""))
    if column is None:
        return {}

    for key in OBJECT_ID_VIEW_ARGS:
        if key in view_args:
            object_id = _resolve_object_id(model, view_args[key])
            return {column: object_id} if object_id is not None else {}

    ids = view_args.get("rison")
    if isinstance(ids, list) and ids and all(isinstance(i, int) for i in ids):
        return {f"{column}s": ids}
    return {}


# Redaction helpers adapted from apache/superset#45353 (Hugh A Miles II).
# What gets masked is described in docs/admin_docs/configuration/event-logging.mdx.
SENSITIVE_PAYLOAD_KEYS = frozenset(
    {
        "access_token",
        "api_key",
        "apikey",
        "auth_token",
        "aws_access_key_id",
        "aws_secret_access_key",
        "aws_session_token",
        "authorization",
        "bearer",
        "client_secret",
        "cookie",
        "credentials",
        "credentials_info",
        "csrf_token",
        "current_password",
        "draft_token",
        "embedded_credentials",
        "encrypted_extra_secrets",
        "guest_token",
        "oauth2_client_info",
        "passcode",
        "passwd",
        "password",
        "passwords",
        "private_key",
        "private_key_password",
        "private_key_pwd",
        "privatekey_body",
        "privatekey_pass",
        "pwd",
        "query_input",
        "refresh_token",
        "sas_token",
        "secret",
        "secret_access_key",
        "service_account_info",
        "session_token",
        "ssh_tunnel_passwords",
        "ssh_tunnel_private_key_passwords",
        "ssh_tunnel_private_keys",
        "token",
    }
)

# What replaces a masked value in a logged record. A literal of its own rather than
# ``PASSWORD_MASK``, which static analysis reads as a password flowing into
# ``StdOutEventLogger``; ``test_redaction_mask_matches_password_mask`` keeps the two
# the same string.
REDACTION_MASK = "X" * 10

# JSON-string fields whose every leaf is a secret by construction.
_ENCRYPTED_JSON_KEYS = frozenset({"encrypted_extra", "masked_encrypted_extra"})

# Fields whose value is a JSON object or the text of one: ``engine_params`` and
# ``metadata_params`` inside ``extra``, which the database dialog keeps as text
# while it is being edited, and the SQL Lab template params (``templateParams`` on
# execute, ``template_params`` on format), which are sent as JSON text.
_JSON_TEXT_KEYS = frozenset(
    {"engine_params", "metadata_params", "templateparams", "template_params"}
)

# Empty values hold nothing to hide and are left as they are.
_EMPTY_VALUES: tuple[Any, ...] = (None, "", {}, [])

# Containers nested deeper than this are masked whole, so a hostile or accidental
# deeply nested payload is redacted without relying on an exception.
_MAX_REDACTION_DEPTH = 64

# Identifiers that may still be logged if a payload cannot be redacted: a string
# of these characters, or a plain integer. Anything else is dropped.
_SAFE_IDENTIFIER = re.compile(r"[A-Za-z0-9_.+:-]{1,64}")
_SAFE_OBJECT_REF = re.compile(r"[A-Za-z0-9_.<>:-]{1,128}")
_DATABASE_ID_FIELD = marshmallow.fields.Integer()


def _mask_leaves(value: Any, depth: int = 0) -> Any:
    """
    Mask every non-empty scalar, keeping the keys and the shape.

    The value under a ``SENSITIVE_PAYLOAD_KEYS`` key is masked whole, as everywhere
    else, so the names of the fields nested under it are not kept either.
    """
    if isinstance(value, (dict, list, tuple)) and depth > _MAX_REDACTION_DEPTH:
        return REDACTION_MASK
    if isinstance(value, dict):
        return {
            key: (
                REDACTION_MASK
                if isinstance(key, str)
                and key.lower() in SENSITIVE_PAYLOAD_KEYS
                and item not in _EMPTY_VALUES
                else _mask_leaves(item, depth + 1)
            )
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [_mask_leaves(item, depth + 1) for item in value]
    return value if value in _EMPTY_VALUES else REDACTION_MASK


def _redact_uri(uri: Any) -> Any:
    """
    Mask the credentials of a SQLAlchemy URI, keeping the rest readable.

    The username, the password and every query value are masked. A URI whose
    parse is ambiguous (an ``@`` after the authority, or more than one ``@`` in
    it, as when a password holds an unencoded ``@``, ``/`` or ``?``) is masked
    whole, as is anything that cannot be parsed or is not a string. Only ``None``
    and the empty string, which hold no URI, are returned as they are.
    """
    if uri is None or (isinstance(uri, str) and not uri):
        return uri
    if not isinstance(uri, str):
        return REDACTION_MASK
    # pylint: disable=import-outside-toplevel
    from superset.databases.utils import make_url_safe

    try:
        _, separator, rest = uri.partition("://")
        if not separator:
            return REDACTION_MASK
        authority_end = next(
            (index for index, char in enumerate(rest) if char in "/?#"), len(rest)
        )
        if "@" in rest[authority_end:] or rest[:authority_end].count("@") > 1:
            return REDACTION_MASK
        url = make_url_safe(uri)
        if url.username:
            url = url.set(username=REDACTION_MASK)
        if url.password:
            url = url.set(password=REDACTION_MASK)
        if url.query:
            url = url.set(query=dict.fromkeys(url.query, REDACTION_MASK))
        return url.render_as_string(hide_password=False)
    except Exception:  # pylint: disable=broad-except
        return REDACTION_MASK  # the exception could quote the URI, so it isn't logged


def _redact_json_string(value: Any, *, all_leaves: bool, depth: int = 0) -> Any:
    """
    Mask the secrets in a JSON-string field such as ``extra``.

    With ``all_leaves`` every value is masked and the keys are kept, otherwise
    sensitive keys and ``connect_args`` are masked. Text stays text and an object
    stays an object. A value that does not parse, or is not a JSON object, is masked
    whole.
    """
    if value in _EMPTY_VALUES:
        return value
    parsed = value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except Exception:  # pylint: disable=broad-except
            return REDACTION_MASK
    if not isinstance(parsed, dict):
        return REDACTION_MASK
    redacted = (
        _mask_leaves(parsed, depth) if all_leaves else _redact_value(parsed, depth)
    )
    if not isinstance(redacted, dict):
        return REDACTION_MASK  # past the depth limit the whole object is masked
    return json.dumps(redacted) if isinstance(value, str) else redacted


def _redact_json_text(value: Any, depth: int) -> Any:
    """
    Redact a field that holds a JSON object or the text of one.

    An object keeps its shape and is redacted by key. Text is parsed and redacted
    like ``extra``. Text that does not parse to an object (an edit in progress, say)
    and a native list or tuple, which have no key to redact by, are masked whole.
    """
    if value in _EMPTY_VALUES:
        return value
    if isinstance(value, dict):
        return _redact_value(value, depth)
    if isinstance(value, (list, tuple)):
        return REDACTION_MASK if value else value
    return _redact_json_string(value, all_leaves=False, depth=depth)


def _redact_events_field(value: Any, depth: int) -> Any:
    """
    Redact an ``events`` field that is logged as it is, not exploded into records.

    JSON text, UTF-8 ``bytes`` or ``bytearray``, a list of objects or an object is
    redacted by key. Text stays text, and a list or an object keeps its type. Bytes
    and bytearray are decoded, so they come back as JSON text (``str``), not as bytes.
    Anything else, text that does not parse and a list that holds more than objects
    included, is masked whole.
    """
    if value in _EMPTY_VALUES:
        return value
    parsed = value
    try:
        if isinstance(parsed, (bytes, bytearray)):
            parsed = bytes(parsed).decode("utf-8")
        if isinstance(parsed, str):
            parsed = json.loads(parsed)
    except Exception:  # pylint: disable=broad-except
        return REDACTION_MASK
    is_batch = isinstance(parsed, list) and all(isinstance(e, dict) for e in parsed)
    if not (is_batch or isinstance(parsed, dict)):
        return REDACTION_MASK
    redacted = _redact_value(parsed, depth)
    if not isinstance(redacted, (list, dict)):
        return REDACTION_MASK  # past the depth limit the whole value is masked
    is_text = isinstance(value, (str, bytes, bytearray))
    return json.dumps(redacted) if is_text else redacted


def _redact_parameters(parameters: Any, depth: int = 0) -> Any:
    """
    Mask a database form's ``parameters``, whose values build the connection URI.

    The username and every ``query`` value are masked along with the sensitive
    keys. Anything that is not a dict (a form-encoded string, say) is masked whole.
    """
    if parameters in _EMPTY_VALUES:
        return parameters
    if not isinstance(parameters, dict):
        return REDACTION_MASK
    redacted = _redact_value(parameters, depth)
    if not isinstance(redacted, dict):
        return REDACTION_MASK  # past the depth limit the whole object is masked
    for key, item in redacted.items():
        if isinstance(key, str) and key.lower() == "username":
            if item not in _EMPTY_VALUES:
                redacted[key] = REDACTION_MASK
    query = parameters.get("query")
    if isinstance(query, dict):
        redacted["query"] = dict.fromkeys(query, REDACTION_MASK)
    elif query:
        redacted["query"] = REDACTION_MASK
    return redacted


def _redact_field(name: Any, item: Any, depth: int) -> Any:
    """Redact one dict entry; ``name`` is the lower-cased key."""
    if name == "sqlalchemy_uri":
        return _redact_uri(item)
    if name == "parameters":
        return _redact_parameters(item, depth)
    if name == "extra":
        return _redact_json_string(item, all_leaves=False, depth=depth)
    if name in _ENCRYPTED_JSON_KEYS:
        return _redact_json_string(item, all_leaves=True, depth=depth)
    if name in _JSON_TEXT_KEYS:
        return _redact_json_text(item, depth)
    if name == "events":
        return _redact_events_field(item, depth)
    if name == "connect_args" and item not in _EMPTY_VALUES:
        return _mask_leaves(item, depth)
    if name in SENSITIVE_PAYLOAD_KEYS and item not in _EMPTY_VALUES:
        return REDACTION_MASK
    return _redact_value(item, depth)


def _is_webhook_recipient(recipient: dict[Any, Any]) -> bool:
    """A report recipient of type ``Webhook``, matched without regard to case."""
    kind = recipient.get("type")
    return (
        isinstance(kind, str)
        and kind.lower() == "webhook"
        and "recipient_config_json" in recipient
    )


def _redact_webhook_config(config: Any) -> Any:
    """
    A Webhook recipient's config with its ``target`` masked.

    The target is a URL that can itself be the credential. Text stays text and an
    object stays an object; text that does not parse to an object is masked whole.
    """
    if config in _EMPTY_VALUES:
        return config
    parsed = config
    if isinstance(config, str):
        try:
            parsed = json.loads(config)
        except Exception:  # pylint: disable=broad-except
            return REDACTION_MASK
    if not isinstance(parsed, dict):
        return REDACTION_MASK
    masked = {
        key: REDACTION_MASK
        if isinstance(key, str)
        and key.lower() == "target"
        and item not in _EMPTY_VALUES
        else item
        for key, item in parsed.items()
    }
    return json.dumps(masked) if isinstance(config, str) else masked


def _redact_value(value: Any, depth: int) -> Any:
    if isinstance(value, (dict, list, tuple)) and depth > _MAX_REDACTION_DEPTH:
        return REDACTION_MASK
    if isinstance(value, dict):
        return {
            key: _redact_field(
                key.lower() if isinstance(key, str) else key, item, depth + 1
            )
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_redact_value(item, depth + 1) for item in value]
    if isinstance(value, tuple):
        return tuple(_redact_value(item, depth + 1) for item in value)
    return value


def _redact_payload(payload: dict[Any, Any], depth: int) -> Any:
    """
    Redact one request payload: key-based redaction, then the report recipients.

    The webhook rule applies to the entries of the payload's own ``recipients`` list,
    which is the report schema's field, and to nothing nested deeper. A dict with the
    same keys elsewhere, in a report's free-form ``extra`` say, is ordinary data.
    """
    redacted = _redact_value(payload, depth)
    recipients = payload.get("recipients")
    if isinstance(redacted, dict) and isinstance(recipients, list):
        for original, item in zip(recipients, redacted["recipients"], strict=True):
            if isinstance(original, dict) and _is_webhook_recipient(original):
                item["recipient_config_json"] = _redact_webhook_config(
                    item["recipient_config_json"]
                )
    return redacted


def _redact_record(item: Any) -> Any:
    """One entry of a list of records: a payload if it is a dict."""
    return (
        _redact_payload(item, 1) if isinstance(item, dict) else _redact_value(item, 1)
    )


def redact_request_payload(value: Any) -> Any:
    """
    Return a copy of ``value`` with its secrets masked, leaving the input as is.

    Values under a ``SENSITIVE_PAYLOAD_KEYS`` key are masked whole at any depth,
    and containers nested deeper than ``_MAX_REDACTION_DEPTH`` are masked whole.
    ``sqlalchemy_uri``, ``parameters``, ``extra``, ``encrypted_extra``,
    ``masked_encrypted_extra`` and ``connect_args`` follow their own rules, see
    the helpers above. The ``Webhook`` recipients of a payload's own ``recipients``
    list have their ``target`` masked.
    """
    if isinstance(value, dict):
        return _redact_payload(value, 0)
    if isinstance(value, list):
        return [_redact_record(item) for item in value]
    return _redact_value(value, 0)


def _coerce_database_id(value: Any) -> int | None:
    """
    The integer a request's ``database_id`` stands for, otherwise ``None``.

    The value is read by the same ``fields.Integer`` the endpoints' schemas use, so
    the logger sees the id the command gets, whatever the field accepts (``"007"``,
    ``7.5``, ``" 7 "``) and ``None`` for what it rejects. A request-supplied value is
    never passed on as it came, only the integer read from it.
    """
    try:
        coerced = _DATABASE_ID_FIELD.deserialize(value)
    except Exception:  # pylint: disable=broad-except
        return None
    return coerced if isinstance(coerced, int) else None


def _fallback_identifiers(
    payload: dict[str, Any],
    object_ref: str | None,
    dashboard_id: int | None,
    slice_id: int | None,
) -> list[dict[str, Any]]:
    """
    The only values logged when redaction fails.

    Nothing request-derived is copied as is: the path and URL rule are read from
    the request itself, ids must be plain integers, and ``object_ref`` and
    ``engine`` must be short strings of identifier characters. Everything else,
    and every container, is dropped.
    """
    record: dict[str, Any] = {}
    if request:
        record["path"] = request.path
        url_rule = str(request.url_rule)
        if url_rule != request.path:
            record["url_rule"] = url_rule
    if isinstance(object_ref, str) and _SAFE_OBJECT_REF.fullmatch(object_ref):
        record["object_ref"] = object_ref
    for key, value in (
        ("dashboard_id", dashboard_id),
        ("slice_id", slice_id),
        ("database_id", _coerce_database_id(payload.get("database_id"))),
    ):
        if value:
            record[key] = value
    engine = payload.get("engine")
    if isinstance(engine, str) and _SAFE_IDENTIFIER.fullmatch(engine):
        record["engine"] = engine
    return [record]


def _decode_event_batch(raw: Any) -> list[dict[str, Any]] | None:
    """
    The events of a batch: JSON text (UTF-8 ``bytes`` included) or a list of objects.
    Anything else, and bytes that are not UTF-8, is ``None``.
    """
    try:
        if isinstance(raw, (bytes, bytearray)):
            raw = bytes(raw).decode("utf-8")
        events = json.loads(raw) if isinstance(raw, str) else raw
    except Exception:  # pylint: disable=broad-except
        return None
    if isinstance(events, list) and all(isinstance(event, dict) for event in events):
        return events
    return None


# The request fields that may be exploded into one record per event. The client
# posts its events as ``events``; a request cannot make another field a batch.
_EXPLODABLE_FIELDS = frozenset({"events"})


def _select_records(
    payload: dict[str, Any],
    form_data: dict[str, Any],
    fallback: Callable[[], list[dict[str, Any]]],
    allow_explode: bool = False,
) -> tuple[list[dict[str, Any]], tuple[dict[str, Any], dict[str, Any]]]:
    """
    The records to log, and the payload and form data the curated arguments are
    taken from.

    ``explode`` is request input, so it is honored only for a view that opts in with
    ``allow_explode``; for any other view the payload itself is logged, whatever the
    request carries. Without an ``explode`` key the payload itself is logged. A key
    that is present
    must hold the name of an approved batch field the request has, whose value
    decodes to a list of objects, and those events are the records, with the batch
    field left out of the curated inputs. Any other value, ``None`` and the empty
    string included, and a batch that cannot be decoded, is rejected: nothing of the
    payload is logged but the validated identifiers of the request, and the curated
    arguments are taken from empty inputs, so a rejected batch reaches no argument.
    """
    if not allow_explode or "explode" not in payload:
        return [payload], (payload, form_data)
    explode_by = payload["explode"]
    if (
        isinstance(explode_by, str)
        and explode_by in _EXPLODABLE_FIELDS
        and explode_by in payload
    ):
        events = _decode_event_batch(payload[explode_by])
        if events is not None:
            # The batch is the records, so its raw text is not curated output too.
            without_batch = {k: v for k, v in payload.items() if k != explode_by}
            return events, (without_batch, form_data)
    return fallback(), ({}, {})


def _redact_log_value(value: Any, fallback: Callable[[], Any]) -> Any:
    """Redact ``value``; if redaction itself fails, return ``fallback()``."""
    try:
        return redact_request_payload(value)
    except Exception:  # pylint: disable=broad-except
        logger.warning("Event log payload could not be redacted; logging identifiers")
        return fallback()


def collect_request_payload(include_request_data: bool = True) -> dict[str, Any]:
    """Collect log payload identifiable from request context"""
    if not request:
        return {}

    payload: dict[str, Any] = {"path": request.path}

    if include_request_data:
        payload.update(request.form.to_dict())
        # URL search params can overwrite POST body.
        payload.update(request.args.to_dict())

        if request.is_json:
            json_payload = request.get_json(cache=True, silent=True) or {}
            # The JSON body is expected to be a dict, but a malformed/
            # unexpected request (e.g. a JSON list or scalar) can slip
            # through to here before payload validation runs. Guard against
            # that so a bad request body only ever results in a 4xx from
            # validation, never a 500 from logging instrumentation.
            if isinstance(json_payload, dict):
                payload.update(json_payload)
            else:
                logger.debug(
                    "Skipping non-dict JSON request body in request payload "
                    "logging: %r",
                    type(json_payload),
                )

    # save URL match pattern in addition to the request path
    url_rule = str(request.url_rule)
    if url_rule != request.path:
        payload["url_rule"] = url_rule

    # remove rison raw string (q=xxx in search params) in favor of
    # rison object (could come from `payload_override`)
    if "rison" in payload and API_URI_RIS_KEY in payload:
        del payload[API_URI_RIS_KEY]
    # delete empty rison object
    if "rison" in payload and not payload["rison"]:
        del payload["rison"]

    return payload


def get_logger_from_status(
    status: int,
) -> tuple[Callable[..., None], str]:
    """
    Return logger method by status of exception.
    Maps logger level to status code level
    """
    log_map = {
        "2": LoggerLevel.INFO,
        "3": LoggerLevel.INFO,
        "4": LoggerLevel.WARNING,
        "5": LoggerLevel.EXCEPTION,
    }
    log_level = log_map[str(status)[0]]

    return (getattr(logger, log_level), log_level)


class AbstractEventLogger(ABC):
    # Parameters that are passed under the `curated_payload` arg to the log method.
    # The ``events`` batch of an ``explode=events`` request is not one of them: its
    # events are the ``records``, and a logger that needs them reads ``records``.
    curated_payload_params = {
        "force",
        "standalone",
        "runAsync",
        "json",
        "csv",
        "queryLimit",
        "select_as_cta",
        # Set on the synchronous re-issue that reads back an async chart-data
        # result, so that row is not counted as an independent cache hit.
        "async_read_back",
    }
    # Similarly, parameters that are passed under the `curated_form_data` arg
    curated_form_data_params = {
        "dashboardId",
        "sliceId",
        "viz_type",
        "force",
        "compare_lag",
        "forecastPeriods",
        "granularity_sqla",
        "legendType",
        "legendOrientation",
        "show_legend",
        "time_grain_sqla",
    }

    def __call__(
        self,
        action: str,
        object_ref: str | None = None,
        log_to_statsd: bool = True,
        duration: timedelta | None = None,
        **payload_override: object,
    ) -> object:
        # pylint: disable=W0201
        self.action = action
        self.object_ref = object_ref
        self.log_to_statsd = log_to_statsd
        self.payload_override = payload_override
        return self

    def __enter__(self) -> None:
        # pylint: disable=W0201
        self.start = datetime.now()

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        # Log data w/ arguments being passed in
        self.log_with_context(
            action=self.action,
            object_ref=self.object_ref,
            log_to_statsd=self.log_to_statsd,
            duration=datetime.now() - self.start,
            **cast(dict[str, Any], self.payload_override),
        )

    @classmethod
    def curate_payload(cls, payload: dict[str, Any]) -> dict[str, Any]:
        """Curate payload to only include relevant keys/safe keys"""
        return {k: v for k, v in payload.items() if k in cls.curated_payload_params}

    @classmethod
    def curate_form_data(cls, payload: dict[str, Any]) -> dict[str, Any]:
        """Curate form_data to only include relevant keys/safe keys"""
        return {k: v for k, v in payload.items() if k in cls.curated_form_data_params}

    @abstractmethod
    def log(  # pylint: disable=too-many-arguments
        self,
        user_id: int | None,
        action: str,
        dashboard_id: int | None,
        duration_ms: int | None,
        slice_id: int | None,
        referrer: str | None,
        curated_payload: dict[str, Any] | None,
        curated_form_data: dict[str, Any] | None,
        *args: Any,
        **kwargs: Any,
    ) -> None:
        pass

    def log_with_context(  # pylint: disable=too-many-locals,too-many-arguments
        self,
        action: str,
        duration: timedelta | None = None,
        object_ref: str | None = None,
        log_to_statsd: bool = True,
        database: Any | None = None,
        include_request_data: bool = True,
        allow_explode: bool = False,
        **payload_override: object,
    ) -> None:
        # pylint: disable=import-outside-toplevel
        from superset import db
        from superset.views.core import get_form_data

        referrer = (
            request.referrer[:1000]
            if include_request_data and request and request.referrer
            else None
        )

        duration_ms = int(duration.total_seconds() * 1000) if duration else None

        # Initial try and grab user_id via flask.g.user
        user_id = get_user_id()

        # Whenever a user is not bounded to a session we
        # need to add them back before logging to capture user_id
        if user_id is None and has_request_context():
            try:
                actual_user = g.get("user", None)
                # Guest/anonymous users (e.g. embedded dashboards) are never
                # DB-mapped, so adding them to the session always fails.
                # This is expected and not worth logging.
                if actual_user is not None and sa_inspect(actual_user, raiseerr=False):
                    db.session.add(actual_user)
                    user_id = get_user_id()
            except Exception as ex:
                logger.debug("Failed to add user to db session: %s", ex)
                user_id = None
        payload = collect_request_payload(include_request_data)
        if object_ref:
            payload["object_ref"] = object_ref
        if payload_override:
            payload.update(payload_override)

        dashboard_id = to_int(payload.get("dashboard_id"))

        database_params: dict[str, Any] = {
            "database_id": _coerce_database_id(payload.get("database_id"))
        }
        if database and type(database).__name__ == "Database":
            database_params = {
                "database_id": database.id,
                "engine": database.backend,
                "database_driver": database.driver,
            }

        form_data: dict[str, Any] = {}
        if "form_data" in payload:
            form_data, _ = get_form_data()
            payload["form_data"] = form_data
            slice_id = form_data.get("slice_id")
        else:
            slice_id = payload.get("slice_id")

        slice_id = to_int(slice_id)

        # Columns beyond the two the abstract ``log()`` names. Passing them as
        # keyword arguments means a logger that has never heard of them simply
        # collects them in ``**kwargs``, exactly as it already does for
        # ``database_id``.
        extra_object_ids = {
            column: to_int(payload.get(column))
            for column in LOG_OBJECT_ID_COLUMNS.values()
            if column not in LOG_NAMED_OBJECT_ID_COLUMNS
        }

        if log_to_statsd:
            stats_logger_manager.instance.incr(action)

        def fallback() -> list[dict[str, Any]]:
            return _fallback_identifiers(payload, object_ref, dashboard_id, slice_id)

        records, (curated_source, curated_form_source) = _select_records(
            payload, form_data, fallback, allow_explode
        )
        records = _redact_log_value(records, fallback)

        self.log(
            user_id,
            action,
            records=records,
            dashboard_id=dashboard_id,
            slice_id=slice_id,
            duration_ms=duration_ms,
            referrer=referrer,
            curated_payload=_redact_log_value(
                self.curate_payload(curated_source), dict
            ),
            curated_form_data=_redact_log_value(
                self.curate_form_data(curated_form_source), dict
            ),
            **extra_object_ids,
            **database_params,
        )

    @contextmanager
    def log_context(
        self,
        action: str,
        object_ref: str | None = None,
        log_to_statsd: bool = True,
        include_request_data: bool = True,
        best_effort: bool = False,
        allow_explode: bool = False,
        **kwargs: Any,
    ) -> Iterator[Callable[..., None]]:
        """
        Log an event with additional information from the request context.
        :param action: a name to identify the event
        :param object_ref: reference to the Python object that triggered this action
        :param log_to_statsd: whether to update statsd counter for the action
        :param include_request_data: whether to include form, query, JSON, and referrer
            data
        :param best_effort: whether event logger failures should be logged and ignored
        :param allow_explode: whether the request's ``explode`` field may split its
            ``events`` batch into one record per event; only the event log view sets it
        """
        payload_override = kwargs.copy()
        start = datetime.now()
        # yield a helper to add additional payload
        yield lambda **kwargs: payload_override.update(kwargs)
        duration = datetime.now() - start

        # take the action from payload_override else take the function param action
        action_str = payload_override.pop("action", action)
        try:
            self.log_with_context(
                action_str,
                duration,
                object_ref,
                log_to_statsd,
                include_request_data=include_request_data,
                allow_explode=allow_explode,
                **payload_override,
            )
        except Exception as ex:  # pylint: disable=broad-except
            if not best_effort:
                raise
            logger.warning(
                "Event logging failed: action=%s error_type=%s",
                action_str,
                type(ex).__name__,
            )

    def _wrapper(
        self,
        f: Callable[..., Any],
        action: str | Callable[..., str] | None = None,
        object_ref: str | Callable[..., str] | Literal[False] | None = None,
        allow_extra_payload: bool | None = False,
        **wrapper_kwargs: Any,
    ) -> Callable[..., Any]:
        @functools.wraps(f)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            action_str = (
                action(*args, **kwargs) if callable(action) else action
            ) or f.__name__
            object_ref_str = (
                object_ref(*args, **kwargs) if callable(object_ref) else object_ref
            ) or (f.__qualname__ if object_ref is not False else None)
            with self.log_context(
                action=action_str, object_ref=object_ref_str, **wrapper_kwargs
            ) as log:
                # Resolve the object's id before the route runs so that delete
                # and purge can still identify the row they are about to remove.
                # Read the URL's own view args (Flask fills request.view_args
                # from the route regardless of what a decorator above this one
                # does to the wrapped function's signature) rather than only
                # this wrapper's own kwargs, which a decorator like
                # with_dashboard can empty out by calling the wrapped function
                # positionally (e.g. f(self, dash)) after resolving the id.
                view = args[0] if args else None
                route_args = dict(kwargs)
                if has_request_context() and request:
                    route_args.update(request.view_args or {})
                log(**kwargs, **get_object_ids_from_view_args(view, route_args))
                if allow_extra_payload:
                    # add a payload updater to the decorated function
                    value = f(*args, add_extra_log_payload=log, **kwargs)
                else:
                    value = f(*args, **kwargs)
            return value

        return wrapper

    def log_this(self, f: Callable[..., Any]) -> Callable[..., Any]:
        """Decorator that uses the function name as the action"""
        return self._wrapper(f)

    def log_this_with_context(
        self, allow_extra_payload: bool = False, **kwargs: Any
    ) -> Callable[..., Any]:
        """Decorator that can override kwargs of log_context"""

        def func(f: Callable[..., Any]) -> Callable[..., Any]:
            return self._wrapper(f, allow_extra_payload=allow_extra_payload, **kwargs)

        return func

    def log_this_with_extra_payload(self, f: Callable[..., Any]) -> Callable[..., Any]:
        """Decorator that instrument `update_log_payload` to kwargs"""
        return self._wrapper(f, allow_extra_payload=True)


def get_event_logger_from_cfg_value(cfg_value: Any) -> AbstractEventLogger:
    """
    This function implements the deprecation of assignment
    of class objects to EVENT_LOGGER configuration, and validates
    type of configured loggers.

    The motivation for this method is to gracefully deprecate the ability to configure
    EVENT_LOGGER with a class type, in favor of preconfigured instances which may have
    required construction-time injection of proprietary or locally-defined dependencies.

    :param cfg_value: The configured EVENT_LOGGER value to be validated
    :return: if cfg_value is a class type, will return a new instance created using a
    default con
    """
    result: Any = cfg_value
    if inspect.isclass(cfg_value):
        logging.warning(
            textwrap.dedent(
                """
                In superset private config, EVENT_LOGGER has been assigned a class
                object. In order to accommodate pre-configured instances without a
                default constructor, assignment of a class is deprecated and may no
                longer work at some point in the future. Please assign an object
                instance of a type that implements
                superset.utils.log.AbstractEventLogger.
                """
            )
        )

        event_logger_type = cast(type[Any], cfg_value)
        result = event_logger_type()

    # Verify that we have a valid logger impl
    if not isinstance(result, AbstractEventLogger):
        raise TypeError(
            "EVENT_LOGGER must be configured with a concrete instance"
            "of superset.utils.log.AbstractEventLogger."
        )

    logging.debug("Configured event logger of type %s", type(result))
    return cast(AbstractEventLogger, result)


class DBEventLogger(AbstractEventLogger):
    """Event logger that commits logs to Superset DB"""

    def log(  # pylint: disable=too-many-arguments,too-many-locals
        self,
        user_id: int | None,
        action: str,
        dashboard_id: int | None,
        duration_ms: int | None,
        slice_id: int | None,
        referrer: str | None,
        *args: Any,
        **kwargs: Any,
    ) -> None:
        # pylint: disable=import-outside-toplevel
        from superset import db
        from superset.models.core import Log

        records = kwargs.get("records", [])
        curated_payload = kwargs.get("curated_payload")
        canvas_id = kwargs.get("canvas_id")

        # If no records but curated_payload exists, use it as a single record
        # This enables MCP middleware logging which passes curated_payload
        if not records and curated_payload:
            records = [curated_payload]

        logs = []
        for record in records:
            json_string: str | None
            try:
                json_string = json.dumps(record)
            except Exception:  # pylint: disable=broad-except
                json_string = None
            log = Log(
                action=action,
                json=json_string,
                dashboard_id=dashboard_id or record.get("dashboard_id"),
                slice_id=slice_id or record.get("slice_id"),
                # Each record first: a beacon batch names the canvas its first
                # event was on, and a batch can span a canvas switch.
                canvas_id=record.get("canvas_id") or canvas_id,
                duration_ms=duration_ms,
                referrer=referrer,
                user_id=user_id,
            )
            logs.append(log)
        try:
            db.session.bulk_save_objects(logs)
            db.session.commit()  # pylint: disable=consider-using-transaction
        except SQLAlchemyError as ex:
            # Log errors but don't raise - logging failures should not break the
            # application. Common in tests where the session may be in prepared state or
            # db is locked
            logging.error("DBEventLogger failed to log event(s)")
            logging.exception(ex)
            # Rollback to clean up the session state
            try:
                db.session.rollback()  # pylint: disable=consider-using-transaction
            except Exception:  # pylint: disable=broad-except
                # If rollback also fails, just continue - don't let issues crash the app
                logging.error(
                    "DBEventLogger failed to rollback the session after failure"
                )


class StdOutEventLogger(AbstractEventLogger):
    """Event logger that prints to stdout for debugging purposes"""

    def log(  # pylint: disable=too-many-arguments
        self,
        user_id: int | None,
        action: str,
        dashboard_id: int | None,
        duration_ms: int | None,
        slice_id: int | None,
        referrer: str | None,
        curated_payload: dict[str, Any] | None,
        curated_form_data: dict[str, Any] | None,
        *args: Any,
        **kwargs: Any,
    ) -> None:
        data = dict(  # pylint: disable=use-dict-literal
            user_id=user_id,
            action=action,
            dashboard_id=dashboard_id,
            duration_ms=duration_ms,
            slice_id=slice_id,
            referrer=referrer,
            curated_payload=curated_payload,
            curated_form_data=curated_form_data,
            **kwargs,
        )
        print("StdOutEventLogger: ", data)
