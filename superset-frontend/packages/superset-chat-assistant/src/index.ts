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
 * Superset's built-in chat assistant, packaged as a built-in extension
 * (SIP-219): it depends on the public extension API (`@apache-superset/core`)
 * and nothing else from Superset, so it can be swapped out like any other
 * chat extension.
 *
 * The host activates it with the same `chat`, `navigation` and
 * `authentication` namespaces it hands to extensions on `window.superset`.
 * Which tier the registration lands in is the host's call: Superset
 * registers it as the default chat, so any chat extension an operator
 * installs takes over, and disposing that extension brings this one back.
 */
import type {
  authentication as authenticationApi,
  chat as chatApi,
  common,
  navigation as navigationApi,
  storage as storageApi,
} from '@apache-superset/core';
import { createChatComponents } from './ChatPanel';
import { ChatSession } from './session';

/** The public namespaces the assistant uses. */
export interface ChatAssistantHost {
  chat: Pick<typeof chatApi, 'registerChat' | 'open' | 'close'>;
  navigation: Pick<typeof navigationApi, 'navigateTo' | 'appRoot'>;
  authentication: Pick<typeof authenticationApi, 'getCSRFToken'>;
  /**
   * The extension's `local` storage tier, where the user's model choice is
   * kept. Without it the assistant skips the setup screen and uses the
   * deployment's settings.
   */
  storage?: storageApi.StorageAccessor;
}

export const CHAT_ASSISTANT = {
  id: 'superset.chat-assistant',
  name: 'Assistant',
  description:
    'A model in your browser, or on a server you run, that uses Superset through MCP.',
};

export function activate(host: ChatAssistantHost): common.Disposable {
  const session = new ChatSession(host);
  const { Trigger, Panel } = createChatComponents(session, host.chat);
  return host.chat.registerChat(CHAT_ASSISTANT, Trigger, Panel);
}

export { ChatSession } from './session';
