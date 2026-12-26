<!--
Licensed to the Apache Software Foundation (ASF) under one
or more contributor license agreements.  See the NOTICE file
distributed with this work for additional information
regarding copyright ownership.  The ASF licenses this file
to you under the Apache License, Version 2.0 (the
"License"); you may not use this file except in compliance
with the License.  You may obtain a copy of the License at

  http://www.apache.org/licenses/LICENSE-2.0

Unless required by applicable law or agreed to in writing,
software distributed under the License is distributed on an
"AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
KIND, either express or implied.  See the License for the
specific language governing permissions and limitations
under the License.
-->

# [SIP] Proposal for default-on audit logging of extension APIs and storage

## [DRAFT — for discussion with the Extensions group, not a formal SIP yet]

This draft goes with a first-cut implementation in the same PR. If the idea
holds up, it can be filed as a SIP using the sections below. It is not meant
to merge as-is.

### Motivation

Extensions run in-process with the host, can register their own REST routes,
and read and write host storage on behalf of users. None of that shows up in
Superset's event log today:

- Routes an extension registers through `@api` go through `api_impl`
  (`superset/core/api/core_api_injection.py`), which sets the route base and
  calls `appbuilder.add_api()` with nothing wrapped around them. The automatic
  `log_this_with_context` wrappers only apply to
  `BaseSupersetModelRestApi` subclasses, and `superset_core`'s `RestApi` is a
  plain FAB `BaseApi`.
- Backend storage calls from `get_context()` (ephemeral and persistent
  state, user and shared scope) have no `event_logger` calls.
- The host storage REST routes and `/api/v1/extensions/` don't use the event
  logger either.

So an admin can't tell which extension read or wrote what, for whom, or how
often. As 7.0 adoption grows and third-party extensions show up, admins will
want that visibility the same way they already have it for dashboards, charts,
SQL Lab and MCP tool calls (`superset/mcp_service/middleware.py` logs every
tool call by default).

The proposal: make audit logging the default for extensions, so admins opt
out rather than extension authors opting in.

### Proposed Change

1. **Extension routes.** In `api_impl`'s extension branch, before
   `appbuilder.add_api()`, wrap every exposed method of the API class. Each
   call records one event named `extension.api.<Class>.<method>` carrying the
   extension id, path, URL rule, user, duration and outcome (the response
   status code, or `error` plus the exception type). Authors don't have to do
   anything, and can't forget to.
2. **Storage.** Log get/set/list/delete at the storage accessor layer
   (`superset/extensions/storage/ephemeral.py` and `persistent.py`) as
   `extension.storage.<ephemeral|persistent>.<op>`, with extension id, key,
   scope (`user` or `shared`), user and outcome. This covers every backend
   call an extension makes through `get_context()`.
3. **Never values.** All events use `include_request_data=False`. The default
   event payload merges the request form, query string and JSON body, so a
   plain `log_this` on a storage write would record the stored value. Records
   carry identifiers only; existing payload redaction still applies on top.
4. **One pipeline.** Everything goes through the existing `event_logger`, so
   it lands wherever `EVENT_LOGGER` already ships events (the `logs` table,
   stdout, a custom logger). No new tables or sinks.
5. **Admin control** through plain config (not a feature flag, since it is
   operational policy rather than a feature in rollout):

   ```python
   EXTENSIONS_AUDIT_LOG = {
       "enabled": True,
       # fnmatch patterns against the extension id or the action name
       "exclude": ["acme.chatty-extension", "extension.storage.ephemeral.get"],
   }
   ```

Not covered by this first cut, and worth deciding here:

- The host storage REST routes (`superset/extensions/storage/api.py`) call
  the DAOs directly, so they bypass the accessor layer. Either decorate those
  routes with `include_request_data=False` or move the hook down to the DAOs
  (which would then also catch host code that uses them).
- Routes registered by calling `appbuilder.add_api()` directly, skipping
  `@api`. Backend code runs in-process, so any hook is a default, not
  enforcement. An app-level `after_request` keyed on `/extensions/` paths
  would catch those too, at the cost of losing the extension id unless it is
  derived from the path.

### New or Changed Public Interfaces

- New config key `EXTENSIONS_AUDIT_LOG` (default `{"enabled": True,
  "exclude": []}`).
- New event-log action names: `extension.api.<Class>.<method>` and
  `extension.storage.<tier>.<op>`, with `extension_id`, `key`, `scope`,
  `outcome` (and `error_type` on failures) in the record.
- No REST endpoint, model, frontend or CLI changes. Extension authors don't
  change anything.

### New dependencies

None.

### Migration Plan and Compatibility

No database migration. On upgrade, the `logs` table (or whatever
`EVENT_LOGGER` writes to) starts receiving extension events. Deployments with
busy extensions may see more log volume; `exclude` or `"enabled": False`
turns that down. Deployments with a custom `EVENT_LOGGER` get the new events
through the same `log()` interface they already implement.

### Rejected Alternatives

- **Opt-in decorator for extension authors.** Easy to forget, and the people
  who most need the visibility (admins) aren't the ones who would add it.
- **Feature flag.** Flags are for features in rollout. This is an
  operational policy admins tune per deployment, so plain config fits
  better.
- **Logging request bodies with redaction.** Redaction works on known
  sensitive key names; extension payloads and stored values are arbitrary,
  so the only safe default is not to record them at all.
- **A separate audit sink.** Duplicates `EVENT_LOGGER`, which admins already
  route wherever they want.

### Open questions

1. **Manifest hints.** Should an extension's manifest be able to ask for less
   logging on chatty routes or keys (e.g. a polling endpoint), with the
   admin's `EXTENSIONS_AUDIT_LOG` always winning?
2. **Raw session and DAO access.** Extensions can reach `get_session()` and
   the injected host DAOs. Do we want anything there (for example, tagging
   DAO calls made inside an extension context), or is that out of scope for
   now?
3. **Denied requests.** FAB's `@protect` returns a 401/403 response rather
   than raising, so the route wrapper records those with their status code.
   Is that what admins want, or should denials go to a separate action name
   so they are easy to alert on? The same question applies to the storage
   REST routes once they are covered.
4. **Read volume.** Should storage `get`/`list` be logged by default, or only
   writes and deletes, with reads opt-in?
