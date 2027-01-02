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

# The chat assistant as a `.supx`

Superset ships the chat assistant bundled into its frontend and activates it
from `src/extensions/builtinExtensions.ts`. That's the production path, and it
doesn't depend on `ENABLE_EXTENSIONS`.

This directory builds the same package (`../src`) as a regular extension too,
which is handy for working on it with hot reload, or for trying a build
against a Superset you don't rebuild. Loaded that way it registers in the
extension tier, so it takes over from the built-in copy while it's installed,
and it reads and writes the same `superset.chat-assistant` storage.

Everything resolves from `superset-frontend/node_modules`, so run
`npm install` in `superset-frontend` first. The commands below need the
`superset-extensions` CLI (`pip install -e superset-extensions-cli`, already in
the dev requirements) and run from this directory.

## Build a `.supx`

```bash
superset-extensions bundle   # writes chat-assistant-<version>.supx
```

## Develop with hot reload

1. Build once, so `dist/manifest.json` exists:

   ```bash
   superset-extensions build
   ```

2. Point a dev Superset at this directory in `superset_config.py` (runtime
   extensions need the flag; the built-in copy doesn't):

   ```python
   FEATURE_FLAGS = {"ENABLE_EXTENSIONS": True}
   LOCAL_EXTENSIONS = ["/path/to/superset-frontend/packages/superset-chat-assistant/extension"]
   BUILTIN_CHAT_ASSISTANT = {"enabled": True}
   ```

3. Start the watcher:

   ```bash
   cd frontend && npm run dev
   ```

   Each save under `../src` rebuilds into `dist/` and updates the manifest's
   remote entry. With Superset in debug mode, the `LOCAL_EXTENSIONS` watcher
   reloads the server; refresh the page to pick up the new build.

Use `npm run dev` rather than `superset-extensions dev` here: the CLI only
watches `frontend/`, and the assistant's code lives in the package's `src/`.
