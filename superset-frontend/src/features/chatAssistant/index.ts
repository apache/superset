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
 * Registers the built-in chat assistant through the public `chat` contribution API,
 * exactly as an extension would. It registers before installed extensions
 * load, so any chat extension an operator installs takes over (the host
 * keeps the most recently registered chat).
 */
import { chat } from 'src/core';
import { ChatAssistantPanel, ChatAssistantTrigger } from './ChatPanel';

export const CHAT_ASSISTANT = {
  id: 'superset.chat-assistant',
  name: 'Assistant',
  description:
    'A model in your browser, or on a server you run, that uses Superset through MCP.',
};

export function registerChatAssistant(): ReturnType<typeof chat.registerChat> {
  return chat.registerChat(
    CHAT_ASSISTANT,
    ChatAssistantTrigger,
    ChatAssistantPanel,
  );
}
