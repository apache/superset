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
import { waitFor } from '@apache-superset/core/testing';
import type { ChatAssistantHost } from './index';
import { MODEL_CHOICE_KEY } from './modelChoice';
import { ChatCompletionsProvider, WebLlmProvider } from './providers';
import { ChatAssistantConfig, ChatSession, createProvider } from './session';

const CONFIG: ChatAssistantConfig = {
  provider: 'webllm',
  webllm_model: 'Qwen3-4B-q4f16_1-MLC',
  webllm_model_url: 'https://models.internal/qwen3-4b',
  webllm_model_lib_url: 'https://models.internal/qwen3-4b.wasm',
  endpoint_url: 'http://admin-llm/v1',
  endpoint_model: 'admin-model',
  mcp_url: '/mcp',
};

const makeStorage = (initial: Record<string, unknown> = {}) => {
  const values = new Map(Object.entries(initial));
  return {
    values,
    get: jest.fn(async (key: string) => (values.get(key) ?? null) as any),
    set: jest.fn(async (key: string, value: unknown) => {
      values.set(key, value);
    }),
    remove: jest.fn(async (key: string) => {
      values.delete(key);
    }),
  };
};

const makeHost = (storage?: ReturnType<typeof makeStorage>) =>
  ({
    chat: { registerChat: jest.fn(), open: jest.fn(), close: jest.fn() },
    navigation: { navigateTo: jest.fn(), appRoot: (path: string) => path },
    authentication: { getCSRFToken: async () => 'csrf' },
    storage,
  }) as unknown as ChatAssistantHost;

const json = (body: unknown) =>
  ({ ok: true, status: 200, json: async () => body }) as Response;

const mockFetch = (config: ChatAssistantConfig = CONFIG) =>
  jest.spyOn(globalThis, 'fetch').mockImplementation(async input => {
    const url = String(input);
    if (url.endsWith('/config/')) return json({ result: config });
    if (url.endsWith('/mcp_token/')) return json({ token: 'jwt' });
    return { ok: false, status: 500, json: async () => ({}) } as Response;
  });

const calledUrls = (fetchMock: jest.SpyInstance) =>
  fetchMock.mock.calls.map(([input]) => String(input));

const setWebGpu = (present: boolean) => {
  if (present) {
    Object.defineProperty(navigator, 'gpu', {
      value: {},
      configurable: true,
    });
  } else {
    delete (navigator as unknown as Record<string, unknown>).gpu;
  }
};

afterEach(() => {
  jest.restoreAllMocks();
  setWebGpu(false);
});

test('createProvider uses an endpoint the user chose', () => {
  const provider = createProvider(CONFIG, true, {
    provider: 'endpoint',
    baseUrl: 'http://my-llm:8000/v1',
    model: 'mine',
  });
  expect(provider).toBeInstanceOf(ChatCompletionsProvider);
  expect(provider.label).toBe('mine (my-llm:8000)');
});

test('createProvider runs the in-browser model the user chose', () => {
  const provider = createProvider(CONFIG, true, {
    provider: 'webllm',
    model: 'Qwen3-8B-q4f16_1-MLC',
  });
  expect(provider).toBeInstanceOf(WebLlmProvider);
  expect(provider.label).toBe('Qwen3-8B-q4f16_1-MLC (in your browser)');
});

test('createProvider falls back to the settings without WebGPU', () => {
  const provider = createProvider(CONFIG, false, {
    provider: 'webllm',
    model: 'Qwen3-8B-q4f16_1-MLC',
  });
  expect(provider).toBeInstanceOf(ChatCompletionsProvider);
  expect(provider.label).toBe('admin-model (admin-llm)');
});

test('first use opens the setup screen and sends nothing', async () => {
  setWebGpu(true);
  const fetchMock = mockFetch();
  const storage = makeStorage();
  const session = new ChatSession(makeHost(storage));

  await session.prepare();
  expect(storage.get).toHaveBeenCalledWith(MODEL_CHOICE_KEY);
  expect(session.getSnapshot().setup).toEqual({
    config: CONFIG,
    initial: { provider: 'webllm', model: 'Qwen3-4B-q4f16_1-MLC' },
    webGpu: true,
    cancellable: false,
  });

  await session.send('hello');
  expect(session.getSnapshot().entries).toEqual([]);
  expect(calledUrls(fetchMock)).toEqual(['/api/v1/chat_assistant/config/']);

  // First use can't be cancelled: there is nothing to go back to.
  session.cancelSetup();
  expect(session.getSnapshot().setup).toBeDefined();
});

test('choosing saves the choice and the next message uses it', async () => {
  const fetchMock = mockFetch();
  const storage = makeStorage();
  const session = new ChatSession(makeHost(storage));
  await session.prepare();

  await session.choose({
    provider: 'endpoint',
    baseUrl: ' http://my-llm:8000/v1 ',
    model: ' mine ',
  });
  expect(storage.values.get(MODEL_CHOICE_KEY)).toEqual({
    provider: 'endpoint',
    baseUrl: 'http://my-llm:8000/v1',
    model: 'mine',
  });
  expect(session.getSnapshot().setup).toBeUndefined();

  await session.send('hello');
  expect(calledUrls(fetchMock)).toContain(
    'http://my-llm:8000/v1/chat/completions',
  );
  expect(calledUrls(fetchMock)).not.toContain(
    'http://admin-llm/v1/chat/completions',
  );
  expect(session.getSnapshot().providerLabel).toBe('mine (my-llm:8000)');
});

test('a saved choice skips the setup screen', async () => {
  mockFetch();
  const storage = makeStorage({
    [MODEL_CHOICE_KEY]: {
      provider: 'endpoint',
      baseUrl: '/llm/v1',
      model: 'saved',
    },
  });
  const session = new ChatSession(makeHost(storage));
  await session.prepare();
  expect(session.getSnapshot().setup).toBeUndefined();
});

test('a saved in-browser choice is asked again where it cannot run', async () => {
  mockFetch();
  const storage = makeStorage({
    [MODEL_CHOICE_KEY]: { provider: 'webllm', model: 'Qwen3-4B-q4f16_1-MLC' },
  });
  const session = new ChatSession(makeHost(storage));
  await session.prepare();
  expect(session.getSnapshot().setup?.initial).toEqual({
    provider: 'endpoint',
    baseUrl: 'http://admin-llm/v1',
    model: 'admin-model',
  });
});

test('a malformed saved value is ignored', async () => {
  mockFetch();
  const storage = makeStorage({ [MODEL_CHOICE_KEY]: { provider: 'x' } });
  const session = new ChatSession(makeHost(storage));
  await session.prepare();
  expect(session.getSnapshot().setup?.cancellable).toBe(false);
});

test('changing the model starts from the current choice and can be cancelled', async () => {
  mockFetch();
  const saved = { provider: 'endpoint', baseUrl: '/llm/v1', model: 'saved' };
  const session = new ChatSession(
    makeHost(makeStorage({ [MODEL_CHOICE_KEY]: saved })),
  );
  await session.prepare();
  expect(session.canChangeModel).toBe(true);

  await session.changeModel();
  expect(session.getSnapshot().setup).toMatchObject({
    initial: saved,
    cancellable: true,
  });
  session.cancelSetup();
  expect(session.getSnapshot().setup).toBeUndefined();
});

test('without storage the deployment settings are used, as before', async () => {
  const fetchMock = mockFetch({ ...CONFIG, provider: 'endpoint' });
  const session = new ChatSession(makeHost());
  expect(session.canChangeModel).toBe(false);

  await session.prepare();
  expect(session.getSnapshot().setup).toBeUndefined();
  expect(fetchMock).not.toHaveBeenCalled();

  await session.send('hello');
  expect(calledUrls(fetchMock)).toContain(
    'http://admin-llm/v1/chat/completions',
  );
});

test('a choice that cannot be saved is still used for the session', async () => {
  const fetchMock = mockFetch();
  const storage = makeStorage();
  storage.set.mockRejectedValue(new Error('QuotaExceededError'));
  const session = new ChatSession(makeHost(storage));
  await session.prepare();
  await session.choose({
    provider: 'endpoint',
    baseUrl: '/llm/v1',
    model: 'm',
  });
  expect(session.getSnapshot().setup).toBeUndefined();

  await session.send('hello');
  expect(calledUrls(fetchMock)).toContain('/llm/v1/chat/completions');
});

test('switching models frees the previous provider', async () => {
  const session = new ChatSession(makeHost(makeStorage()));
  const dispose = jest.fn(async () => {});
  (session as unknown as { provider: unknown }).provider = { dispose };
  await session.choose({
    provider: 'endpoint',
    baseUrl: '/llm/v1',
    model: 'm',
  });
  expect(dispose).toHaveBeenCalled();
});

test('a publish the person did not clearly ask for waits for a click, even with confirm_writes off', async () => {
  let turn = 0;
  jest.spyOn(globalThis, 'fetch').mockImplementation(async input => {
    const url = String(input);
    if (url.endsWith('/config/')) {
      return json({
        result: { ...CONFIG, provider: 'endpoint', confirm_writes: false },
      });
    }
    if (url.endsWith('/chat/completions')) {
      turn += 1;
      const content =
        turn === 1
          ? '<tool_call>{"name":"publish_canvas","arguments":{}}</tool_call>'
          : 'Черновик готов.';
      return json({ choices: [{ message: { content } }] });
    }
    return { ok: false, status: 500, json: async () => ({}) } as Response;
  });
  const session = new ChatSession(makeHost());

  const sent = session.send('Опубликуй этот холст');
  await waitFor(() =>
    expect(session.getSnapshot().pending).toEqual({
      name: 'publish_canvas',
      arguments: {},
    }),
  );
  session.answer(false);
  await sent;

  expect(session.getSnapshot().pending).toBeUndefined();
  expect(session.getSnapshot().entries).toContainEqual(
    expect.objectContaining({
      kind: 'tool',
      name: 'publish_canvas',
      status: 'declined',
    }),
  );
});
