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
 * Built-in extensions (SIP-219): features that ship with Superset as their own
 * workspace packages (`packages/*`), written against the public extension API
 * only, so a deployment can replace them with an extension of its own.
 *
 * They are bundled statically and activated here, independent of
 * `ENABLE_EXTENSIONS` and of the runtime extension loader. Each one registers
 * in the default tier of its contribution point, so an installed extension
 * that contributes the same thing takes over, and disposing it brings the
 * built-in back.
 */
import type { common } from '@apache-superset/core';
import { activate as activateChatAssistant } from '@apache-superset/chat-assistant';
import {
  authentication,
  chat,
  navigation,
  registerDefaultChat,
} from 'src/core';
import getBootstrapData from 'src/utils/getBootstrapData';

export function activateBuiltinExtensions(): common.Disposable[] {
  const conf = getBootstrapData().common?.conf;
  const disposables: common.Disposable[] = [];

  // The chat assistant is off unless BUILTIN_CHAT_ASSISTANT enables it.
  if (conf?.BUILTIN_CHAT_ASSISTANT_ENABLED) {
    disposables.push(
      activateChatAssistant({
        chat: { ...chat, registerChat: registerDefaultChat },
        navigation,
        authentication,
      }),
    );
  }

  return disposables;
}
