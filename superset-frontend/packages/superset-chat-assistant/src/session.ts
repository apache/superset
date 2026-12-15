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
 * The chat session: transcript, provider, MCP bridge and pending
 * confirmation, kept outside React so it survives the panel closing and
 * moving between display modes.
 */
import type { ChatAssistantHost } from './index';
import {
  ChatAgent,
  LlmProvider,
  ParsedToolCall,
  TranscriptEntry,
} from './agent';
import { McpClient } from './mcpClient';
import {
  ChatCompletionsProvider,
  hasWebGpu,
  LoadProgress,
  WebLlmProvider,
} from './providers';
import { ToolBridge } from './tools';

/** Served by `GET /api/v1/chat_assistant/config/` (`BUILTIN_CHAT_ASSISTANT`). */
export interface ChatAssistantConfig {
  provider: 'webllm' | 'endpoint';
  webllm_model?: string;
  webllm_model_url?: string | null;
  webllm_model_lib_url?: string | null;
  endpoint_url?: string | null;
  endpoint_model?: string | null;
  mcp_url: string;
  /** Ask before each write tool runs (default off: writes land in a draft). */
  confirm_writes?: boolean;
}

export type SessionStatus =
  | { state: 'idle' }
  | { state: 'loading'; progress: number; text: string }
  | { state: 'thinking' }
  | { state: 'error'; message: string };

export interface SessionSnapshot {
  entries: TranscriptEntry[];
  status: SessionStatus;
  pending?: ParsedToolCall;
  providerLabel?: string;
  configured: boolean;
}

type Listener = () => void;

/**
 * A call to the assistant's own Superset endpoints, through the public API:
 * rooted at the deployment's application root, with the session cookie and
 * the CSRF token.
 */
async function callApi<T>(
  host: ChatAssistantHost,
  method: 'GET' | 'POST',
  path: string,
): Promise<T> {
  const headers: Record<string, string> = { Accept: 'application/json' };
  if (method !== 'GET') {
    const csrf = await host.authentication.getCSRFToken();
    if (csrf) headers['X-CSRFToken'] = csrf;
  }
  const response = await fetch(host.navigation.appRoot(path), {
    method,
    headers,
    credentials: 'same-origin',
  });
  if (!response.ok) {
    throw new Error(`${method} ${path} failed: ${response.status}`);
  }
  return (await response.json()) as T;
}

async function fetchToken(host: ChatAssistantHost): Promise<string> {
  const json = await callApi<{ token: string }>(
    host,
    'POST',
    '/api/v1/chat_assistant/mcp_token/',
  );
  return json.token;
}

async function fetchConfig(
  host: ChatAssistantHost,
): Promise<ChatAssistantConfig> {
  const json = await callApi<{ result: ChatAssistantConfig }>(
    host,
    'GET',
    '/api/v1/chat_assistant/config/',
  );
  return json.result;
}

/**
 * The provider for `config`: the in-browser model, or the configured
 * endpoint when that is the provider or the browser has no WebGPU.
 */
export function createProvider(
  config: ChatAssistantConfig,
  webGpu = hasWebGpu(),
): ChatCompletionsProvider | WebLlmProvider {
  if (config.provider === 'endpoint' || !webGpu) {
    if (!config.endpoint_url || !config.endpoint_model) {
      throw new Error(
        config.provider === 'endpoint'
          ? 'No model endpoint is configured.'
          : 'This browser has no WebGPU and no model endpoint is configured.',
      );
    }
    return new ChatCompletionsProvider({
      baseUrl: config.endpoint_url,
      model: config.endpoint_model,
    });
  }
  return new WebLlmProvider({
    model: config.webllm_model,
    modelUrl: config.webllm_model_url,
    modelLibUrl: config.webllm_model_lib_url,
  });
}

function toAppPath(url: string): string {
  try {
    const parsed = new URL(url, window.location.origin);
    return `${parsed.pathname}${parsed.search}${parsed.hash}`;
  } catch {
    return url;
  }
}

export class ChatSession {
  constructor(private host: ChatAssistantHost) {}

  private listeners = new Set<Listener>();

  private snapshot: SessionSnapshot = {
    entries: [],
    status: { state: 'idle' },
    configured: false,
  };

  private agent: ChatAgent | undefined;

  private provider: LlmProvider | undefined;

  private confirmWrites = false;

  private resolveConfirm: ((ok: boolean) => void) | undefined;

  subscribe = (listener: Listener) => {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
    };
  };

  getSnapshot = () => this.snapshot;

  private update(patch: Partial<SessionSnapshot>) {
    this.snapshot = { ...this.snapshot, ...patch };
    this.listeners.forEach(listener => listener());
  }

  private push(entry: TranscriptEntry) {
    this.update({ entries: [...this.snapshot.entries, entry] });
  }

  private async ensureAgent(): Promise<ChatAgent> {
    if (this.agent) return this.agent;
    const config = await fetchConfig(this.host);
    this.confirmWrites = !!config.confirm_writes;
    const mcp = new McpClient({
      url: config.mcp_url,
      getToken: () => fetchToken(this.host),
    });
    const bridge = new ToolBridge(mcp);
    const provider = createProvider(config);
    if (provider instanceof WebLlmProvider) {
      this.update({
        status: { state: 'loading', progress: 0, text: 'Loading model' },
      });
      await provider.load((p: LoadProgress) =>
        this.update({
          status: { state: 'loading', progress: p.progress, text: p.text },
        }),
      );
    }
    this.provider = provider;
    this.agent = new ChatAgent(this.provider, bridge);
    try {
      this.agent.datasets = await bridge.listDatasetNames();
    } catch {
      // The list is a hint; the tools still resolve names on their own.
    }
    this.update({ providerLabel: this.provider.label, configured: true });
    return this.agent;
  }

  async send(text: string) {
    if (!text.trim() || this.snapshot.status.state === 'thinking') return;
    this.push({ kind: 'user', text });
    try {
      const agent = await this.ensureAgent();
      this.update({ status: { state: 'thinking' } });
      await agent.send(text, {
        // Writes run as the user and land in an unsaved draft, so asking
        // before each one is opt-in (`confirm_writes`).
        confirm: call =>
          this.confirmWrites
            ? new Promise<boolean>(resolve => {
                this.resolveConfirm = resolve;
                this.update({ pending: call });
              })
            : Promise.resolve(true),
        onEntry: entry => this.push(entry),
        onNavigate: url => this.host.navigation.navigateTo(toAppPath(url)),
      });
      this.update({ status: { state: 'idle' } });
    } catch (error) {
      this.update({
        status: { state: 'error', message: (error as Error).message },
      });
    }
  }

  answer(ok: boolean) {
    const resolve = this.resolveConfirm;
    this.resolveConfirm = undefined;
    this.update({ pending: undefined });
    resolve?.(ok);
  }
}
