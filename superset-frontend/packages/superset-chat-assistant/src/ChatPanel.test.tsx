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
import { render, screen, userEvent } from '@apache-superset/core/testing';
import { ChatAssistantPanel } from './ChatPanel';
import type { ChatAssistantHost } from './index';
import { MODEL_CHOICE_KEY } from './modelChoice';
import { ChatSession } from './session';

const CONFIG = {
  provider: 'endpoint',
  endpoint_url: 'http://admin-llm/v1',
  endpoint_model: 'admin-model',
  mcp_url: '/mcp',
};

const makeStorage = (initial: Record<string, unknown> = {}) => {
  const values = new Map(Object.entries(initial));
  return {
    values,
    get: async (key: string) => (values.get(key) ?? null) as any,
    set: async (key: string, value: unknown) => {
      values.set(key, value);
    },
    remove: async (key: string) => {
      values.delete(key);
    },
  };
};

const renderPanel = (storage?: ReturnType<typeof makeStorage>) => {
  const host = {
    chat: { registerChat: jest.fn(), open: jest.fn(), close: jest.fn() },
    navigation: { navigateTo: jest.fn(), appRoot: (path: string) => path },
    authentication: { getCSRFToken: async () => 'csrf' },
    storage,
  } as unknown as ChatAssistantHost;
  const session = new ChatSession(host);
  render(<ChatAssistantPanel session={session} chat={host.chat} />);
  return session;
};

beforeEach(() => {
  jest.spyOn(globalThis, 'fetch').mockImplementation(
    async () =>
      ({
        ok: true,
        status: 200,
        json: async () => ({ result: CONFIG }),
      }) as Response,
  );
});

afterEach(() => {
  jest.restoreAllMocks();
});

test('asks for a model on first use, then shows the chat', async () => {
  const storage = makeStorage();
  renderPanel(storage);

  expect(
    await screen.findByRole('dialog', { name: 'Choose a model' }),
  ).toBeVisible();
  expect(screen.getByRole('textbox', { name: 'Message' })).toBeDisabled();
  expect(
    screen.queryByRole('button', { name: 'Change model' }),
  ).not.toBeInTheDocument();

  await userEvent.click(screen.getByRole('button', { name: 'Use this model' }));
  expect(
    screen.queryByRole('dialog', { name: 'Choose a model' }),
  ).not.toBeInTheDocument();
  expect(storage.values.get(MODEL_CHOICE_KEY)).toEqual({
    provider: 'endpoint',
    baseUrl: 'http://admin-llm/v1',
    model: 'admin-model',
  });
  expect(screen.getByRole('textbox', { name: 'Message' })).toBeEnabled();

  await userEvent.click(screen.getByRole('button', { name: 'Change model' }));
  expect(
    await screen.findByRole('dialog', { name: 'Choose a model' }),
  ).toBeVisible();
  await userEvent.click(screen.getByRole('button', { name: 'Cancel' }));
  expect(
    screen.queryByRole('dialog', { name: 'Choose a model' }),
  ).not.toBeInTheDocument();
});

test('without storage there is no setup screen or model switcher', async () => {
  renderPanel();
  expect(await screen.findByRole('textbox', { name: 'Message' })).toBeEnabled();
  expect(
    screen.queryByRole('dialog', { name: 'Choose a model' }),
  ).not.toBeInTheDocument();
  expect(
    screen.queryByRole('button', { name: 'Change model' }),
  ).not.toBeInTheDocument();
});
