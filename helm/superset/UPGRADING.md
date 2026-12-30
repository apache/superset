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

# Upgrading the Superset Helm Chart

## Upgrading to chart 0.24.0

Chart 0.24.0 hardens several defaults. Review these before upgrading:

### 1. Bundled Redis now requires authentication

`redis.auth.enabled` now defaults to `true`. When the bundled Redis is used
(`redis.enabled: true`) the chart generates a random password into a managed
Secret (`<release>-redis-auth`) on first install, reuses it on subsequent
upgrades, and wires it through to Superset's cache and Celery broker
connections automatically. No action is needed for the default setup.

- To supply your own password, set `cache.password` (it is stored in the same
  managed Secret and used by both Superset and the bundled Redis). The legacy
  `supersetNode.connections.redis_password` and `redis.auth.password` are
  honored the same way, in that order of precedence. When `cache.host` points at
  another Redis, only `redis.auth.password` applies to the bundled one.
  `global.redis.password` overrides `redis.auth.password`, as in the Redis
  subchart.
- If `extraSecretEnv` sets a `REDIS_HOST` or `REDIS_PASSWORD` that differs from
  the host or password Superset uses for the bundled Redis (an empty value
  counts as different), rendering fails: move them to `cache.host` and
  `cache.password`. The chart cannot detect overrides made through `extraEnv`,
  `extraEnvRaw` or `envFromSecrets`, so set `cache.host` / `cache.password` for
  those as well.
- If your values set `redis.auth.existingSecret: ""` (the previous default), the
  Redis subchart creates its own Secret. Set `redis.auth.password`, which is
  passed to Superset, or remove the override to use the managed Secret.
- If an earlier release set `redis.auth.password` and passed it to Superset via
  `cacheUrl`/`celeryUrl` or `extraSecretEnv`, keep it in your values (or copy
  it to `cache.password`) so the Redis password does not change on upgrade.
- If an earlier release enabled `redis.auth.enabled` and relied on the previous
  default `redis.auth.password: superset`, set `cache.password: superset` (or
  your own value, updating `cacheUrl`/`celeryUrl` to match) before upgrading;
  the default is now empty, which generates a new password.
- With `secretEnv.create: false`, the chart cannot hand a generated password to
  your externally managed env Secret. Set `cache.password` (and `REDIS_PASSWORD`
  in that Secret) or point `redis.auth.existingSecret` at a Secret you manage.
- To manage the Secret entirely yourself, point `redis.auth.existingSecret` at
  your own Secret (key `redis-password`, or the one named by
  `redis.auth.existingSecretPasswordKey`) and set `cache.password` so Superset
  can authenticate.
- The name `<release>-redis-auth` is reserved for the managed Secret. If you
  already have your own Secret with that name, rename it and point
  `redis.auth.existingSecret` at the new name before upgrading.
- To rename the key in the managed Secret on an existing release, set
  `redis.auth.password` together with `redis.auth.existingSecretPasswordKey`.
  Without it the Redis subchart looks up the new key in the stored Secret and
  the upgrade fails to render.
- A bring-your-own Redis (`redis.enabled: false`) is unaffected; configure
  `cache.password` / `cache.user` as before.
- If `cache.host` (or the legacy `supersetNode.connections.redis_host` /
  `cluster.redisServiceName`) points at anything other than the bundled Redis
  Services, Superset does not receive the bundled Redis password, even with
  `redis.enabled: true`. Set `cache.password` if that host needs one.
  If it is an alias or IP address of the bundled Redis, also set
  `redis.auth.password` to the same value.
- `cache.cacheUrl` and `cache.celeryUrl` are rendered as-is. If they point at
  the bundled Redis, set `cache.password` and add the same password
  (URL-encoded) to both URLs before upgrading, e.g.
  `redis://:<password>@<release>-redis-headless:6379/1`.
- `configOverrides` that build their own Redis URLs from `REDIS_HOST` and
  `REDIS_PORT` (for example a `CeleryConfig` with
  `broker_url = f"redis://{env('REDIS_HOST')}:{env('REDIS_PORT')}/0"`) need the
  password as well. Use the chart's `CELERY_REDIS_URL` there, or add
  `:{quote(env('REDIS_PASSWORD'), safe='')}@` before the host in the URL.
- With `redis.sentinel.enabled: true`, the bundled sentinels require the same
  password. If `cache.sentinel` points at them, set `cache.password` and
  `cache.sentinel.password` to the same value.
- With `redis.serviceBindings.enabled: true`, set `redis.auth.password` to the
  same value as `cache.password`, because the Redis subchart builds the binding
  Secret from `redis.auth.password`.

> **Template-only renderers (`helm template`, Argo CD):** the generated
> password is reused by reading the stored Secret with `lookup`, which needs
> cluster access. Without it every render generates a new password, Superset
> pods roll onto it, and the running Redis keeps the old one. Set
> `cache.password` (or point `redis.auth.existingSecret` at a Secret you
> manage) when deploying this way.

> **Changing the password later:** the Redis pods read the managed Secret only
> at startup and their pod spec does not change with it. After changing
> `cache.password` on an existing release, restart Redis as well, e.g.
> `kubectl rollout restart statefulset/<release>-redis-master`. The Superset
> pods, including the WebSocket server, roll on their own.

> **Rolling back to an earlier chart:** the earlier chart does not remove
> `REDIS_PASSWORD` from the live `<fullname>-env` Secret, so Superset would keep
> sending it to a Redis without a password. Delete that Secret right before
> `helm rollback`, which creates it again.

### 2. Pods run as a non-root user by default (breaking for some bootstrap scripts)

`runAsUser` now defaults to `1000` (the non-root `superset` user shipped by the
official image) instead of `0`, and the web pod asserts `runAsNonRoot: true`.

> **Action required if your `bootstrapScript` installs anything.** The image's
> virtualenv (`/app/.venv`) is owned by root, so a `bootstrapScript` that runs
> `pip install` / `uv pip install` (the documented way to add database
> drivers) or installs system packages fails as uid 1000, and Superset starts
> without those packages. Set `runAsUser: 0` to restore the previous behavior,
> or bake the packages into a custom image.

> **Web `service.port` below 1024** (for example `80`): the web server binds this
> port inside the container, which uid 1000 may not be allowed to do, depending
> on the container runtime. Use a port of 1024 or higher, or set `runAsUser: 0`.

> **Existing persistent volumes** mounted through `extraVolumes` may hold files
> written as root. Set `fsGroup` in the matching `podSecurityContext`, change
> the ownership of the files to uid 1000, or keep `runAsUser: 0`.

> **Web pods with a root container** (for example a root entry in
> `supersetNode.extraInitContainers` or `supersetNode.extraContainers`) do not
> start with `runAsNonRoot: true`. Set
> `supersetNode.podSecurityContext.runAsNonRoot: false` for them. This is not
> needed when `runAsUser` is `0` in `supersetNode.podSecurityContext` or
> `supersetNode.containerSecurityContext`, as the chart then leaves
> `runAsNonRoot` out.

### 3. NetworkPolicy for the bundled Redis

A NetworkPolicy (`<fullname>-redis-ingress`) restricting ingress to the bundled
Redis to the Superset pods (and to other Redis pods, for replication and
sentinel) is created by default (`networkPolicies.enabled: true`). It only
takes effect with a CNI that enforces NetworkPolicy and has no effect on a
bring-your-own Redis. It is skipped when the Redis subchart's own policy is
enabled (`redis.networkPolicy.enabled: true`). Scrapes of `redis.metrics` from
other pods are not allowed by it. Set `networkPolicies.enabled: false` to opt
out.

## Upgrading to chart 0.20.0

Chart 0.20.0 introduces a structured connection schema. The old keys listed below are **DEPRECATED** — they still work (auto-mapped to the new keys at render time) and a deprecation warning is printed in `helm install`/`helm upgrade` NOTES, but they will be removed in a future release. Migrate as soon as possible.

### 1. Connection schema: `supersetNode.connections.*` → `database.*` / `cache.*`

**Before (deprecated — still honored):**

```yaml
supersetNode:
  connections:
    db_host: "pg-host"
    db_port: "5432"
    db_user: "superset"
    db_pass: "superset"
    db_name: "superset"
    redis_host: "redis-host"
    redis_port: "6379"
    redis_cache_db: "1"
    redis_celery_db: "0"
    redis_driver: "rediss"
```

**After (new structured keys — recommended):**

```yaml
database:
  host: "pg-host"
  port: 5432
  user: "superset"
  password: "superset"
  name: "superset"

cache:
  host: "redis-host"
  port: 6379
  cacheDb: 1
  celeryDb: 0
  driver: "rediss"   # optional: custom Redis driver / TLS variant
```

Key-by-key mapping summary:

| Old key | New key |
|---|---|
| `supersetNode.connections.db_host` | `database.host` |
| `supersetNode.connections.db_port` | `database.port` |
| `supersetNode.connections.db_user` | `database.user` |
| `supersetNode.connections.db_pass` | `database.password` |
| `supersetNode.connections.db_name` | `database.name` |
| `supersetNode.connections.redis_host` | `cache.host` |
| `supersetNode.connections.redis_port` | `cache.port` |
| `supersetNode.connections.redis_cache_db` | `cache.cacheDb` |
| `supersetNode.connections.redis_celery_db` | `cache.celeryDb` |
| `supersetNode.connections.redis_driver` | `cache.driver` |

### 2. Service account: root `serviceAccountName` → `serviceAccount.name`

**Before (deprecated — still honored):**

```yaml
serviceAccountName: my-sa
```

**After (new key — recommended):**

```yaml
serviceAccount:
  name: my-sa
```

### 3. Init script: `init.initscript` is deprecated and replaced by the built-in template

> **This is a behavior change.** The chart no longer uses `init.initscript`. The init script is rendered
> entirely from an internal chart template (`superset.initScript`), which runs the full initialization
> sequence:
>
> 1. `superset db upgrade` — applies all pending database schema migrations
> 2. `superset init` — initializes roles and permissions
> 3. Admin user creation (when `init.createAdmin: true`)
> 4. Example data loading (when `init.loadExamples: true`)
> 5. Datasource import (when `import_datasources.yaml` is present)
>
> A future PR will optionally split the database migration step into a dedicated upgrade Job for
> zero-downtime deployments. Until that PR lands, migrations run as part of the init Job above.

If you customized `init.initscript` in your `values.yaml`, that customization is silently ignored.
Move any customizations to `config` or `configOverrides`:

```yaml
# Move custom Python config here:
config:
  MY_SETTING: "value"

configOverrides:
  my_custom_override: |
    # Python snippet appended to superset_config.py
    MY_SETTING = "value"
```

If your use case cannot be covered by `config` or `configOverrides`, please open an issue so the maintainers
can evaluate extending the template.

### 4. New top-level sections: `config.*` and `featureFlags.*`

Two new sections provide direct Superset configuration passthrough without needing raw `configOverrides`.

**`config.*` — direct Superset config properties:**

```yaml
config:
  SECRET_KEY: "$(SUPERSET_SECRET_KEY)"
  ROW_LIMIT: 50000
  WTF_CSRF_ENABLED: true
  SQLALCHEMY_POOL_SIZE: 10
```

Each key is injected verbatim into `superset_config.py`. String values are quoted; non-string values
(integers, booleans) are rendered as-is.

**`featureFlags.*` — feature flag overrides:**

```yaml
featureFlags:
  ALERT_REPORTS: true
  DASHBOARD_RBAC: true
  ENABLE_TEMPLATE_PROCESSING: false
```

This is equivalent to setting `FEATURE_FLAGS = {...}` in `superset_config.py`, but is more readable and
schema-validated.

### 5. `values.schema.json` — early validation

The chart now ships a `values.schema.json` that validates the values you provide. Wrong types (e.g., a string
where an integer is expected) or unknown keys in structured sections will cause `helm install`/`helm upgrade`
to fail immediately with a descriptive error instead of producing a broken deployment.

If you get a validation error after upgrading, check that your overridden values match the types documented in
`values.yaml` and the schema.
