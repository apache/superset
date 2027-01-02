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
import { activate, CHAT_ASSISTANT, ChatAssistantHost, ChatSession } from '.';

const makeHost = () => {
  const dispose = jest.fn();
  const host = {
    chat: {
      registerChat: jest.fn(() => ({ dispose })),
      open: jest.fn(),
      close: jest.fn(),
    },
    navigation: {
      navigateTo: jest.fn(),
      appRoot: jest.fn((path: string) => `/analytics${path}`),
    },
    authentication: { getCSRFToken: jest.fn(async () => 'csrf-token') },
  };
  return { host: host as unknown as ChatAssistantHost, mocks: host, dispose };
};

afterEach(() => {
  jest.restoreAllMocks();
});

test('activate registers through the chat API it is given', () => {
  const { host, mocks, dispose } = makeHost();
  const registration = activate(host);

  expect(mocks.chat.registerChat).toHaveBeenCalledTimes(1);
  const [descriptor, trigger, panel] = mocks.chat.registerChat.mock
    .calls[0] as unknown[] as [typeof CHAT_ASSISTANT, unknown, unknown];
  expect(descriptor).toEqual(CHAT_ASSISTANT);
  expect(typeof trigger).toBe('function');
  expect(typeof panel).toBe('function');

  registration.dispose();
  expect(dispose).toHaveBeenCalled();
});

test('the session calls its endpoints under the application root', async () => {
  const { host, mocks } = makeHost();
  const fetchMock = jest.spyOn(globalThis, 'fetch').mockImplementation(
    async () =>
      ({
        ok: false,
        status: 403,
        json: async () => ({}),
      }) as Response,
  );

  const session = new ChatSession(host);
  await session.send('hello');

  expect(mocks.navigation.appRoot).toHaveBeenCalledWith(
    '/api/v1/chat_assistant/config/',
  );
  expect(fetchMock).toHaveBeenCalledWith(
    '/analytics/api/v1/chat_assistant/config/',
    expect.objectContaining({ method: 'GET', credentials: 'same-origin' }),
  );
  expect(session.getSnapshot().status).toEqual({
    state: 'error',
    message: 'GET /api/v1/chat_assistant/config/ failed: 403',
  });
});

test('the MCP token is minted with a POST carrying the CSRF token', async () => {
  const { host } = makeHost();
  const json = (body: unknown) =>
    ({ ok: true, status: 200, json: async () => body }) as Response;
  const fetchMock = jest
    .spyOn(globalThis, 'fetch')
    .mockImplementation(async input => {
      const url = String(input);
      if (url.endsWith('/config/')) {
        return json({
          result: {
            provider: 'endpoint',
            endpoint_url: 'http://localhost:11434/v1',
            endpoint_model: 'test-model',
            mcp_url: '/mcp',
          },
        });
      }
      if (url.endsWith('/mcp_token/')) return json({ token: 'jwt' });
      return { ok: false, status: 500, json: async () => ({}) } as Response;
    });

  await new ChatSession(host).send('hello');

  expect(fetchMock).toHaveBeenCalledWith(
    '/analytics/api/v1/chat_assistant/mcp_token/',
    expect.objectContaining({
      method: 'POST',
      headers: expect.objectContaining({ 'X-CSRFToken': 'csrf-token' }),
    }),
  );
});
