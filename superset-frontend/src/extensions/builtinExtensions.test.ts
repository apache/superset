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
import { activate } from '@apache-superset/chat-assistant';
import getBootstrapData from 'src/utils/getBootstrapData';
import { activateBuiltinExtensions } from './builtinExtensions';

jest.mock('src/utils/getBootstrapData', () => ({
  ...jest.requireActual('src/utils/getBootstrapData'),
  __esModule: true,
  default: jest.fn(() => ({
    user: { userId: 1 },
    common: { conf: { BUILTIN_CHAT_ASSISTANT_ENABLED: true } },
  })),
}));

jest.mock('@apache-superset/chat-assistant', () => ({
  ...jest.requireActual('@apache-superset/chat-assistant'),
  activate: jest.fn(() => ({ dispose: jest.fn() })),
}));

afterEach(() => {
  localStorage.clear();
});

test('the chat assistant gets local storage namespaced to its own id', async () => {
  activateBuiltinExtensions();
  const [[host]] = (activate as jest.Mock).mock.calls;

  await host.storage.set('modelChoice', { provider: 'webllm', model: 'm' });
  const keys = Object.keys(localStorage);
  expect(keys).toHaveLength(1);
  expect(keys[0]).toContain('superset.chat-assistant');
  expect(keys[0]).toContain('modelChoice');
  expect(await host.storage.get('modelChoice')).toEqual({
    provider: 'webllm',
    model: 'm',
  });
});

test('the chat assistant is not activated when it is off', () => {
  (activate as jest.Mock).mockClear();
  (getBootstrapData as jest.Mock).mockReturnValueOnce({ common: { conf: {} } });
  expect(activateBuiltinExtensions()).toEqual([]);
  expect(activate).not.toHaveBeenCalled();
});
