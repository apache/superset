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
 * The user's model choice: which model the assistant runs, picked on first
 * use and kept in the extension's storage.
 *
 * It lives in the `local` tier (this browser, this user). Whether a browser
 * can run an in-browser model is a property of the device, and the `local`
 * tier works whether or not `ENABLE_EXTENSIONS` is on. Nothing secret is
 * stored here.
 */
import type { ChatAssistantConfig } from './session';
import { DEFAULT_WEBLLM_MODEL } from './providers';

export type ModelChoice =
  | { provider: 'webllm'; model: string }
  | { provider: 'endpoint'; baseUrl: string; model: string };

/** Storage key for the saved choice. */
export const MODEL_CHOICE_KEY = 'modelChoice';

export interface WebLlmModelOption {
  id: string;
  label: string;
  /** GPU memory the model needs (WebLLM's `vram_required_MB`), rounded. */
  memory: string;
}

/**
 * In-browser models offered on the setup screen, smallest first. All are
 * in WebLLM's prebuilt list and handle the `<tool_call>` format (see
 * "Choosing a model" in the admin docs). Smaller models load faster and fit
 * more GPUs but make more mistakes with tools.
 */
export const WEBLLM_MODELS: WebLlmModelOption[] = [
  { id: 'Qwen3-1.7B-q4f16_1-MLC', label: 'Qwen3 1.7B', memory: '2 GB' },
  { id: DEFAULT_WEBLLM_MODEL, label: 'Qwen3 4B', memory: '3.4 GB' },
  { id: 'Qwen3-8B-q4f16_1-MLC', label: 'Qwen3 8B', memory: '5.7 GB' },
];

/**
 * The in-browser models to offer. The deployment's configured model always
 * comes first. With self-hosted weights, only that model is offered: the
 * self-hosted URLs belong to it, and the deployment's CSP may not allow
 * WebLLM's default hosts.
 */
export function webLlmModelOptions(
  config: ChatAssistantConfig,
): WebLlmModelOption[] {
  const configured = config.webllm_model || DEFAULT_WEBLLM_MODEL;
  const known = WEBLLM_MODELS.find(option => option.id === configured);
  const first: WebLlmModelOption = known ?? {
    id: configured,
    label: configured,
    memory: '',
  };
  if (config.webllm_model_url || config.webllm_model_lib_url) return [first];
  return [first, ...WEBLLM_MODELS.filter(option => option.id !== configured)];
}

/**
 * Whether this deployment and browser can run an in-browser model. The
 * deployment has to serve WebLLM (its CSP only allows WebLLM's hosts and
 * WebAssembly when `provider` is "webllm"), and the browser needs WebGPU.
 */
export function canRunInBrowser(
  config: ChatAssistantConfig,
  webGpu: boolean,
): boolean {
  return config.provider === 'webllm' && webGpu;
}

/** The choice the setup screen starts from: the deployment's defaults. */
export function defaultChoice(
  config: ChatAssistantConfig,
  webGpu: boolean,
): ModelChoice {
  if (canRunInBrowser(config, webGpu)) {
    return {
      provider: 'webllm',
      model: config.webllm_model || DEFAULT_WEBLLM_MODEL,
    };
  }
  return {
    provider: 'endpoint',
    baseUrl: config.endpoint_url ?? '',
    model: config.endpoint_model ?? '',
  };
}

const nonEmpty = (value: unknown): value is string =>
  typeof value === 'string' && value.trim().length > 0;

/** Narrows a stored value to a usable `ModelChoice`. */
export function isModelChoice(value: unknown): value is ModelChoice {
  const candidate = value as Record<string, unknown> | null;
  if (!candidate || typeof candidate !== 'object') return false;
  if (candidate.provider === 'webllm') return nonEmpty(candidate.model);
  if (candidate.provider === 'endpoint') {
    return nonEmpty(candidate.baseUrl) && nonEmpty(candidate.model);
  }
  return false;
}

/**
 * Whether a saved choice still works here: an in-browser choice needs a
 * deployment and browser that can run it, and one of the offered models.
 */
export function isChoiceUsable(
  choice: ModelChoice,
  config: ChatAssistantConfig,
  webGpu: boolean,
): boolean {
  if (choice.provider === 'endpoint') return true;
  return (
    canRunInBrowser(config, webGpu) &&
    webLlmModelOptions(config).some(option => option.id === choice.model)
  );
}
