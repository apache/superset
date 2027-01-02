/**
 * Licensed to the Apache Software Foundation (ASF) under one
 * or more contributor license agreements.  See the NOTICE file
 * distributed with this work for additional information
 * regarding copyright ownership.  The ASF licenses this file
 * to you under the Apache License, Version 2.0 (the
 * "License"); you may not use this file except in compliance
 * with the License.  You may obtain a copy of the License at
 *
 *   http://www.apache.org/licenses/LICENSE-2.0
 *
 * Unless required by applicable law or agreed to in writing,
 * software distributed under the License is distributed on an
 * "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
 * KIND, either express or implied.  See the License for the
 * specific language governing permissions and limitations
 * under the License.
 */

/**

/**
 * Entry point of the chat assistant's `.supx` build (see ../../README.md).
 *
 * Production Superset doesn't load this: it bundles the package statically
 * and activates it from `src/extensions/builtinExtensions.ts`. This entry
 * runs the same `activate` when the package is loaded as a runtime extension
 * instead, either from a `.supx` or from `LOCAL_EXTENSIONS` while developing.
 * It registers in the extension tier, so it takes over from the built-in copy
 * while it is loaded.
 */
import {
  authentication,
  chat,
  extensions,
  navigation,
} from '@apache-superset/core';
import { activate } from '../../../src';

// Bound to this extension by the loader, so storage is namespaced to
// `superset.chat-assistant`, the same id the built-in copy uses.
const context = extensions.getContext();

activate({
  chat,
  navigation,
  authentication,
  get storage() {
    // Where the browser blocks storage, go without (as the built-in does).
    try {
      return context.storage.local;
    } catch {
      return undefined;
    }
  },
});
