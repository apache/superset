---
title: Semantic layer cache invalidation
sidebar_position: 21
---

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

# Save configuration and reload metadata

Saving a semantic layer's configuration increments its metadata database
`cache_version` in the same transaction, including when the configuration is
unchanged. Description-only updates leave the version unchanged. Failed saves
roll back both configuration and version. `configuration_version` continues to
identify the configuration format, independently of cache invalidation.

For upstream-only changes, open the saved layer's configuration editor and select
**Reload metadata**. Unsaved edits must be saved or discarded first. The action
clears the host cache generation, shows **Cache cleared; reload to fetch metadata**,
and closes the editor. Reload the affected Explore or dashboard tab to fetch
metadata, using the browser's existing unsaved-change guards. Save retains its
ordinary close-and-refresh behavior; reload the affected tab afterward too.

`POST /api/v1/semantic_layer/<uuid>/clear_cache` accepts only `{}`. It requires
`can_write` on `SemanticLayer`, access to that layer, and connection modification
authority (`current_user_can_modify_object`). Guests and view-edit-only users
cannot clear a connection. Success means the database increment committed; it
performs no provider discovery and does not assert upstream health. A subsequent
read failure is separate from a successful Save or clear.

## Provider SDK contract

Providers implement one factory, invoked before eager discovery:

```python
@classmethod
def from_configuration(
    cls,
    configuration: dict[str, Any],
    *,
    cache_token: str,
    context: SemanticExecutionContext,
    transport: ProviderTransport,
    credentials: SemanticCredentials | None = None,
) -> SemanticLayer: ...
```

The context and reserved credentials channel are described in the
[execution contract](extensions/extension-points/semantic-layers.md#execution-context). The host captures a database/workspace-scoped layer UUID and version
once per metadata session (the ordinary request/task session); this is the layer's
**metadata generation**, passed to providers as `cache_token`. The namespace is
an opaque digest of the durable installation identity stored in the active metadata
database, not its connection address. Host aliases, proxy/default ports, database
aliases, credentials, driver adapters, connection query options and `SECRET_KEY`
do not affect it. `SEMANTIC_LAYER_CACHE_NAMESPACE`, when nonempty, replaces that
identity with an operator-provided, globally unique workspace name. Configure it
when sharing one metadata database across tenants or cloning a database into an
isolated workspace: a full clone also copies the installation identity. A callable
may return the active workspace, but web, Celery and MCP
contexts must resolve the same value for the same workspace. The host captures it
once per layer per session. A metadata session must not span workspaces. No URL
or credential is exposed in the token.

Switching from the address-derived default causes a one-time cache miss for
semantic-layer results after deployment. Roll web, worker and MCP processes
together so they use the same key scheme. An existing explicit namespace keeps
its key scheme. After restoring a backup, clear surviving caches or rotate the
explicit namespace to prevent reuse of generations captured before the restore.

Providers with process-local metadata caches must include the supplied token
alongside existing endpoint, credential, role and view scope **before**
any dictionary lookup or eager discovery. Their returned SDK views echo the
token they were discovered under through `metadata_cache_token`; never relabel
previously cached members with a later token. Runtime schema helpers receiving
the layer's configuration must preserve its operation identity too. Keep
existing expiries and prune retired dictionary generations to bound memory.
Providers without local metadata caches may carry the token onward; this does
not clear vendor or warehouse server caches.
Until a provider honours the supplied factory token in its caches, it cannot
promise complete metadata reload support. Provider adoption must accompany host
deployment for complete invalidation.

Host result, annotation-source, compatibility and value-suggestion cache keys
include the captured generation (`SemanticView.metadata_generation` on the host
ORM view) while preserving their other key dimensions. The SDK view's
`metadata_cache_token` is only the provider's echo and never keys host caches.
Containment caches must likewise key on the host generation, optionally
alongside the provider token; the host ORM view also exposes it as
`metadata_cache_token` for that integration. A legacy SDK view may return
`None`; that must not disable host invalidation. Provider tokens keep their
existing `str | None` contract. The containment integration is tracked
in [#42760](https://github.com/apache/superset/pull/42760).

With the `CACHE_QUERY_BY_USER` feature flag enabled, host chart-data result keys
also include the requesting user's server-authenticated principal ID, so logged-in
users do not share cached results. Embedded guests share one fixed guest
partition, because semantic views refuse guest row rules, and anonymous requests
share another; both stay apart from entries cached while the flag was off. The
key uses the principal, not the execution-context `identity_digest`, so
`SECRET_KEY` rotation leaves result identity unchanged. Value-suggestion keys
are partitioned the same way, and so is a semantic-layer containment cache whose
provider declares `GLOBAL` scope; compatibility keys are not.

Old entries expire normally. A page reload clears browser structure promises and
rehydrates Explore state. Reload does not create/delete saved views, widen
allow-lists, rewrite chart selections, or automatically execute charts. Removed
members produce ordinary validation errors.

An in-flight fetch during a clear can repopulate a stale entry; clear again if
necessary. Captured keys normally keep that entry under its old version. There
is no coordinated publication, fencing, polling, revalidation or guarantee that
all workers observe an identical upstream catalog. Responses already in flight
are not recalled.
