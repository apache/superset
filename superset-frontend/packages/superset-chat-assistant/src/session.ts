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
  defaultChoice,
  isChoiceUsable,
  isModelChoice,
  MODEL_CHOICE_KEY,
  ModelChoice,
} from './modelChoice';
import {
  ChatCompletionsProvider,
  DEFAULT_WEBLLM_MODEL,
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
  /**
   * The setup screen, when it is showing: where to start the form from and
   * what this browser can run. It opens on first use (no saved choice) and
   * from "Change model".
   */
  setup?: SetupState;
}

export interface SetupState {
  config: ChatAssistantConfig;
  initial: ModelChoice;
  webGpu: boolean;
  /** False on first use, when there is nothing to go back to. */
  cancellable: boolean;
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
 * The provider for `config`: the user's `choice` when there is one, else the
 * in-browser model, or the configured endpoint when that is the provider or
 * the browser has no WebGPU.
 */
export function createProvider(
  config: ChatAssistantConfig,
  webGpu = hasWebGpu(),
  choice?: ModelChoice | null,
): ChatCompletionsProvider | WebLlmProvider {
  if (choice?.provider === 'endpoint') {
    return new ChatCompletionsProvider({
      baseUrl: choice.baseUrl,
      model: choice.model,
    });
  }
  if (choice?.provider === 'webllm' && webGpu) {
    // Self-hosted URLs belong to the configured model only.
    const own = choice.model === (config.webllm_model || DEFAULT_WEBLLM_MODEL);
    return new WebLlmProvider({
      model: choice.model,
      modelUrl: own ? config.webllm_model_url : null,
      modelLibUrl: own ? config.webllm_model_lib_url : null,
    });
  }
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

  /** Whether there is storage to keep a model choice in. */
  get canChangeModel(): boolean {
    return !!this.host.storage;
  }

  private listeners = new Set<Listener>();

  private snapshot: SessionSnapshot = {
    entries: [],
    status: { state: 'idle' },
    configured: false,
  };

  private agent: ChatAgent | undefined;

  private provider: LlmProvider | undefined;

  private confirmWrites = false;

  private config: Promise<ChatAssistantConfig> | undefined;

  /** The saved choice; undefined until read (or with no storage). */
  private choice: ModelChoice | null | undefined;

  private prepared: Promise<void> | undefined;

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

  private getConfig(): Promise<ChatAssistantConfig> {
    if (!this.config) {
      this.config = fetchConfig(this.host).catch(error => {
        // Let the next call try again.
        this.config = undefined;
        throw error;
      });
    }
    return this.config;
  }

  /**
   * Reads the saved model choice, and opens the setup screen when there is
   * none (or it no longer works here). Called when the panel first shows.
   * Without extension storage there is nothing to read, and the deployment's
   * settings are used as before.
   */
  prepare(): Promise<void> {
    if (!this.prepared) {
      this.prepared = this.readChoice().catch(error => {
        this.prepared = undefined;
        this.update({
          status: { state: 'error', message: (error as Error).message },
        });
      });
    }
    return this.prepared;
  }

  private async readChoice() {
    const { storage } = this.host;
    if (!storage) return;
    const [config, saved] = await Promise.all([
      this.getConfig(),
      storage.get(MODEL_CHOICE_KEY).catch(() => null),
    ]);
    const webGpu = hasWebGpu();
    if (isModelChoice(saved) && isChoiceUsable(saved, config, webGpu)) {
      this.choice = saved;
      return;
    }
    this.choice = null;
    this.update({
      setup: {
        config,
        initial: defaultChoice(config, webGpu),
        webGpu,
        cancellable: false,
      },
    });
  }

  /** Opens the setup screen to change the model. */
  async changeModel() {
    const config = await this.getConfig();
    const webGpu = hasWebGpu();
    this.update({
      setup: {
        config,
        initial: this.choice ?? defaultChoice(config, webGpu),
        webGpu,
        cancellable: true,
      },
    });
  }

  cancelSetup() {
    if (this.snapshot.setup?.cancellable) this.update({ setup: undefined });
  }

  /**
   * Saves `choice` and uses it from the next message on. The conversation
   * so far stays on screen, but the new model starts fresh.
   */
  async choose(choice: ModelChoice) {
    if (!isModelChoice(choice)) return;
    const normalized: ModelChoice =
      choice.provider === 'endpoint'
        ? {
            provider: 'endpoint',
            baseUrl: choice.baseUrl.trim(),
            model: choice.model.trim(),
          }
        : { provider: 'webllm', model: choice.model };
    try {
      await this.host.storage?.set(MODEL_CHOICE_KEY, normalized);
    } catch {
      // Not saved (storage blocked or full): still use it for this session.
    }
    this.choice = normalized;
    const previous = this.provider;
    this.agent = undefined;
    this.provider = undefined;
    previous?.dispose?.().catch(() => {});
    this.update({
      setup: undefined,
      configured: false,
      providerLabel: undefined,
      status: { state: 'idle' },
    });
  }

  private async ensureAgent(): Promise<ChatAgent> {
    if (this.agent) return this.agent;
    const config = await this.getConfig();
    this.confirmWrites = !!config.confirm_writes;
    const mcp = new McpClient({
      url: config.mcp_url,
      getToken: () => fetchToken(this.host),
    });
    const bridge = new ToolBridge(mcp);
    const provider = createProvider(config, hasWebGpu(), this.choice);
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
    if (
      !text.trim() ||
      this.snapshot.setup ||
      this.snapshot.status.state === 'thinking' ||
      this.snapshot.status.state === 'loading'
    ) {
      return;
    }
    // Don't send to a model the user hasn't picked yet.
    if (this.host.storage) {
      await this.prepare();
      if (this.snapshot.setup) return;
    }
    this.push({ kind: 'user', text });
    try {
      const agent = await this.ensureAgent();
      this.update({ status: { state: 'thinking' } });
      await agent.send(text, {
        // Writes run as the user and land in an unsaved draft, so asking
        // before each one is opt-in (`confirm_writes`). A publish the person
        // did not clearly ask for (`required`) is always asked about.
        confirm: (call, required) =>
          this.confirmWrites || required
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
