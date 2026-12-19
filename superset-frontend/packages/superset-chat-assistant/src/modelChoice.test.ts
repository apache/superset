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
import {
  canRunInBrowser,
  defaultChoice,
  isChoiceUsable,
  isModelChoice,
  WEBLLM_MODELS,
  webLlmModelOptions,
} from './modelChoice';
import { DEFAULT_WEBLLM_MODEL } from './providers';
import type { ChatAssistantConfig } from './session';

const WEBLLM: ChatAssistantConfig = { provider: 'webllm', mcp_url: '/mcp' };
const ENDPOINT: ChatAssistantConfig = {
  provider: 'endpoint',
  endpoint_url: 'http://llm.internal/v1',
  endpoint_model: 'served-model',
  mcp_url: '/mcp',
};

test('isModelChoice accepts complete choices only', () => {
  expect(isModelChoice({ provider: 'webllm', model: 'm' })).toBe(true);
  expect(
    isModelChoice({ provider: 'endpoint', baseUrl: '/llm/v1', model: 'm' }),
  ).toBe(true);
  expect(isModelChoice({ provider: 'webllm', model: ' ' })).toBe(false);
  expect(isModelChoice({ provider: 'endpoint', model: 'm' })).toBe(false);
  expect(isModelChoice({ provider: 'other', model: 'm' })).toBe(false);
  expect(isModelChoice(null)).toBe(false);
  expect(isModelChoice('webllm')).toBe(false);
});

test('the configured in-browser model is offered first', () => {
  const options = webLlmModelOptions({
    ...WEBLLM,
    webllm_model: 'Qwen3-8B-q4f16_1-MLC',
  });
  expect(options[0].id).toBe('Qwen3-8B-q4f16_1-MLC');
  expect(options).toHaveLength(WEBLLM_MODELS.length);
  expect(new Set(options.map(option => option.id)).size).toBe(options.length);
});

test('a configured model outside the list is still offered', () => {
  const options = webLlmModelOptions({ ...WEBLLM, webllm_model: 'my-model' });
  expect(options[0]).toEqual({ id: 'my-model', label: 'my-model', memory: '' });
  expect(options).toHaveLength(WEBLLM_MODELS.length + 1);
});

test('with self-hosted weights only the configured model is offered', () => {
  const options = webLlmModelOptions({
    ...WEBLLM,
    webllm_model_url: 'https://models.internal/qwen3-4b',
    webllm_model_lib_url: 'https://models.internal/qwen3-4b.wasm',
  });
  expect(options.map(option => option.id)).toEqual([DEFAULT_WEBLLM_MODEL]);
});

test('in-browser models need a WebLLM deployment and WebGPU', () => {
  expect(canRunInBrowser(WEBLLM, true)).toBe(true);
  expect(canRunInBrowser(WEBLLM, false)).toBe(false);
  expect(canRunInBrowser(ENDPOINT, true)).toBe(false);
});

test('the default choice follows the deployment and the browser', () => {
  expect(defaultChoice(WEBLLM, true)).toEqual({
    provider: 'webllm',
    model: DEFAULT_WEBLLM_MODEL,
  });
  expect(defaultChoice(WEBLLM, false)).toEqual({
    provider: 'endpoint',
    baseUrl: '',
    model: '',
  });
  expect(defaultChoice(ENDPOINT, true)).toEqual({
    provider: 'endpoint',
    baseUrl: 'http://llm.internal/v1',
    model: 'served-model',
  });
});

test('a saved in-browser choice is dropped where it cannot run', () => {
  const saved = { provider: 'webllm' as const, model: DEFAULT_WEBLLM_MODEL };
  expect(isChoiceUsable(saved, WEBLLM, true)).toBe(true);
  expect(isChoiceUsable(saved, WEBLLM, false)).toBe(false);
  expect(isChoiceUsable(saved, ENDPOINT, true)).toBe(false);
  expect(
    isChoiceUsable({ provider: 'webllm', model: 'gone' }, WEBLLM, true),
  ).toBe(false);
  expect(
    isChoiceUsable(
      { provider: 'endpoint', baseUrl: '/llm/v1', model: 'm' },
      ENDPOINT,
      false,
    ),
  ).toBe(true);
});
