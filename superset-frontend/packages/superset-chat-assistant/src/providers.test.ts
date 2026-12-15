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
  ChatCompletionsProvider,
  DEFAULT_WEBLLM_MODEL,
  webLlmAppConfig,
} from './providers';

test('chat-completions provider posts the messages and returns the reply', async () => {
  const fetchImpl = jest.fn(async () => ({
    ok: true,
    json: async () => ({ choices: [{ message: { content: 'hi' } }] }),
  })) as unknown as typeof fetch;
  const provider = new ChatCompletionsProvider(
    { baseUrl: 'http://localhost:8080/v1/', model: 'local-model' },
    fetchImpl,
  );
  const reply = await provider.complete([{ role: 'user', content: 'hello' }]);
  expect(reply).toBe('hi');
  const [[url, init]] = (fetchImpl as jest.Mock).mock.calls;
  expect(url).toBe('http://localhost:8080/v1/chat/completions');
  expect(init.headers.Authorization).toBeUndefined();
  expect(JSON.parse(init.body)).toEqual({
    model: 'local-model',
    messages: [{ role: 'user', content: 'hello' }],
    temperature: 0,
  });
  expect(provider.label).toBe('local-model (localhost:8080)');
});

test('chat-completions provider accepts a same-origin path', () => {
  const provider = new ChatCompletionsProvider({
    baseUrl: '/llm/v1',
    model: 'm',
  });
  expect(provider.label).toBe(`m (${window.location.host})`);
});

test('chat-completions provider surfaces HTTP errors', async () => {
  const fetchImpl = jest.fn(async () => ({
    ok: false,
    status: 503,
  })) as unknown as typeof fetch;
  const provider = new ChatCompletionsProvider(
    { baseUrl: 'http://x/v1', model: 'm' },
    fetchImpl,
  );
  await expect(provider.complete([])).rejects.toThrow('returned 503');
});

const PREBUILT = {
  useIndexedDBCache: false,
  model_list: [
    {
      model: 'https://weights.example/mlc/Qwen3-4B-q4f16_1-MLC',
      model_id: 'Qwen3-4B-q4f16_1-MLC',
      model_lib: 'https://libs.example/Qwen3-4B.wasm',
      overrides: { context_window_size: 4096 },
    },
    {
      model: 'https://weights.example/mlc/other',
      model_id: 'other',
      model_lib: 'https://libs.example/other.wasm',
    },
  ],
};

test('webLlmAppConfig keeps the prebuilt list when nothing is self-hosted', () => {
  expect(webLlmAppConfig(PREBUILT, { model: 'other' })).toBe(PREBUILT);
});

test('webLlmAppConfig points the chosen model at self-hosted files', () => {
  const config = webLlmAppConfig(PREBUILT, {
    modelUrl: 'https://models.internal/qwen3-4b',
    modelLibUrl: 'https://models.internal/qwen3-4b.wasm',
  });
  expect(config.model_list[0]).toEqual({
    model: 'https://models.internal/qwen3-4b',
    model_id: DEFAULT_WEBLLM_MODEL,
    model_lib: 'https://models.internal/qwen3-4b.wasm',
    overrides: { context_window_size: 4096 },
  });
  expect(config.model_list).toHaveLength(2);
  expect(config.useIndexedDBCache).toBe(false);
});

test('webLlmAppConfig needs both URLs for a model it does not know', () => {
  expect(() =>
    webLlmAppConfig(PREBUILT, {
      model: 'my-model',
      modelUrl: 'https://models.internal/my-model',
    }),
  ).toThrow('set both webllm_model_url and webllm_model_lib_url');
});
