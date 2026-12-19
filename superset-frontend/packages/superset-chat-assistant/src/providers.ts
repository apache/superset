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
 * Model providers, behind one small interface (`LlmProvider`).
 *
 * - `WebLlmProvider` runs an open-weight model on the user's GPU (WebGPU).
 *   The runtime loads lazily in its own chunk the first time the chat is
 *   used, so neither it nor the weights touch the main bundle, and prompts
 *   and data never leave the browser.
 * - `ChatCompletionsProvider` talks to any OpenAI-compatible
 *   `/chat/completions` endpoint the operator runs. It is also the fallback
 *   when the browser has no WebGPU.
 */
import type { ChatMessage, LlmProvider } from './agent';

export const DEFAULT_WEBLLM_MODEL = 'Qwen3-4B-q4f16_1-MLC';

export function hasWebGpu(): boolean {
  return typeof navigator !== 'undefined' && 'gpu' in navigator;
}

export interface LoadProgress {
  progress: number;
  text: string;
}

export interface WebLlmConfig {
  model?: string;
  /** Self-hosted weights; files are fetched from `<modelUrl>/resolve/main/`. */
  modelUrl?: string | null;
  /** Self-hosted model library (.wasm). */
  modelLibUrl?: string | null;
}

interface ModelRecord {
  model: string;
  model_id: string;
  model_lib: string;
  [key: string]: unknown;
}

/**
 * The WebLLM app config for `config`: the prebuilt list, with the chosen
 * model's weight and library URLs replaced when they are self-hosted.
 */
export function webLlmAppConfig(
  prebuilt: { model_list: ModelRecord[]; [key: string]: unknown },
  config: WebLlmConfig,
) {
  const modelId = config.model || DEFAULT_WEBLLM_MODEL;
  if (!config.modelUrl && !config.modelLibUrl) return prebuilt;
  const known = prebuilt.model_list.find(record => record.model_id === modelId);
  const record: ModelRecord = {
    ...known,
    model_id: modelId,
    model: config.modelUrl || known?.model || '',
    model_lib: config.modelLibUrl || known?.model_lib || '',
  };
  if (!record.model || !record.model_lib) {
    throw new Error(
      `Model "${modelId}" is not in WebLLM's prebuilt list: set both webllm_model_url and webllm_model_lib_url.`,
    );
  }
  return {
    ...prebuilt,
    model_list: [
      record,
      ...prebuilt.model_list.filter(entry => entry.model_id !== modelId),
    ],
  };
}

export class WebLlmProvider implements LlmProvider {
  readonly label: string;

  private config: WebLlmConfig;

  private engine: any;

  constructor(config: WebLlmConfig = {}) {
    this.config = config;
    this.label = `${config.model || DEFAULT_WEBLLM_MODEL} (in your browser)`;
  }

  async load(onProgress?: (p: LoadProgress) => void): Promise<void> {
    if (this.engine) return;
    const webllm = await import(
      /* webpackChunkName: "chat-assistant-webllm" */ '@mlc-ai/web-llm'
    );
    this.engine = await webllm.CreateMLCEngine(
      this.config.model || DEFAULT_WEBLLM_MODEL,
      {
        appConfig: webLlmAppConfig(
          webllm.prebuiltAppConfig as any,
          this.config,
        ) as any,
        initProgressCallback: (report: { progress: number; text: string }) =>
          onProgress?.({ progress: report.progress, text: report.text }),
      },
    );
  }

  async dispose(): Promise<void> {
    const { engine } = this;
    this.engine = undefined;
    await engine?.unload?.();
  }

  async complete(messages: ChatMessage[]): Promise<string> {
    await this.load();
    const reply = await this.engine.chat.completions.create({
      messages,
      temperature: 0,
      max_tokens: 768,
      // Models with a thinking mode answer directly; others ignore this.
      extra_body: { enable_thinking: false },
    });
    return reply.choices?.[0]?.message?.content ?? '';
  }
}

export interface ChatCompletionsConfig {
  /** Base URL, e.g. http://localhost:11434/v1 or /llm/v1 behind a proxy. */
  baseUrl: string;
  model: string;
}

export class ChatCompletionsProvider implements LlmProvider {
  readonly label: string;

  private config: ChatCompletionsConfig;

  private fetchImpl: typeof fetch;

  constructor(config: ChatCompletionsConfig, fetchImpl?: typeof fetch) {
    this.config = config;
    const { host } = new URL(
      config.baseUrl,
      typeof window === 'undefined'
        ? 'http://localhost'
        : window.location.origin,
    );
    this.label = `${config.model} (${host})`;
    this.fetchImpl = fetchImpl ?? ((...args) => fetch(...args));
  }

  async complete(
    messages: ChatMessage[],
    signal?: AbortSignal,
  ): Promise<string> {
    const url = `${this.config.baseUrl.replace(/\/$/, '')}/chat/completions`;
    // No credentials from the browser: put the endpoint behind a gateway
    // that authenticates the user (or on a private network) instead.
    const response = await this.fetchImpl(url, {
      method: 'POST',
      signal,
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        model: this.config.model,
        messages,
        temperature: 0,
      }),
    });
    if (!response.ok) {
      throw new Error(`Model endpoint returned ${response.status}`);
    }
    const json = await response.json();
    return json?.choices?.[0]?.message?.content ?? '';
  }
}
