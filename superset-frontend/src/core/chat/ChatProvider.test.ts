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
import { createElement } from 'react';
import ChatProvider from './ChatProvider';

const trigger = () => createElement('button', null, 'Bubble');
const panel = () => createElement('div', null, 'Panel');

beforeEach(() => {
  ChatProvider.getInstance().reset();
});

test('returns the singleton instance', () => {
  expect(ChatProvider.getInstance()).toBe(ChatProvider.getInstance());
});

test('getChat returns undefined when no chat is registered', () => {
  expect(ChatProvider.getInstance().getChat()).toBeUndefined();
});

test('registerChat sets the registration and returns the descriptor copy', () => {
  const provider = ChatProvider.getInstance();
  const descriptor = { id: 'acme.chat', name: 'Acme Chat' };
  const disposable = provider.registerChat(descriptor, trigger, panel);

  expect(provider.getChat()).toEqual(descriptor);
  disposable.dispose();
});

test('the last-registered chat wins and logs a warning', () => {
  const provider = ChatProvider.getInstance();
  const warn = jest.spyOn(console, 'warn').mockImplementation(() => {});

  provider.registerChat({ id: 'first.chat', name: 'First' }, trigger, panel);
  provider.registerChat({ id: 'second.chat', name: 'Second' }, trigger, panel);

  expect(provider.getChat()?.id).toBe('second.chat');
  expect(warn).toHaveBeenCalledTimes(1);
  expect(warn.mock.calls[0][0]).toContain('second.chat');
  expect(warn.mock.calls[0][0]).toContain('first.chat');
  warn.mockRestore();
});

test('re-registering with a different id replaces the active chat', () => {
  const provider = ChatProvider.getInstance();
  jest.spyOn(console, 'warn').mockImplementation(() => {});

  provider.registerChat({ id: 'first.chat', name: 'First' }, trigger, panel);
  expect(provider.getChat()?.id).toBe('first.chat');

  provider.registerChat({ id: 'second.chat', name: 'Second' }, trigger, panel);
  expect(provider.getChat()?.id).toBe('second.chat');

  jest.restoreAllMocks();
});

test('disposing the registration clears it', () => {
  const provider = ChatProvider.getInstance();
  const disposable = provider.registerChat(
    { id: 'acme.chat', name: 'Acme' },
    trigger,
    panel,
  );

  disposable.dispose();

  expect(provider.getChat()).toBeUndefined();
});

test('disposing twice fires unregister only once', () => {
  const provider = ChatProvider.getInstance();
  const unregistered = jest.fn();
  provider.onDidUnregisterChat(unregistered);

  const disposable = provider.registerChat(
    { id: 'acme.chat', name: 'Acme' },
    trigger,
    panel,
  );
  disposable.dispose();
  disposable.dispose();

  expect(unregistered).toHaveBeenCalledTimes(1);
});

test('onDidRegisterChat and onDidUnregisterChat fire with the descriptor', () => {
  const provider = ChatProvider.getInstance();
  const registered = jest.fn();
  const unregistered = jest.fn();
  provider.onDidRegisterChat(registered);
  provider.onDidUnregisterChat(unregistered);

  const descriptor = { id: 'acme.chat', name: 'Acme' };
  const disposable = provider.registerChat(descriptor, trigger, panel);

  expect(registered).toHaveBeenCalledWith(descriptor);
  expect(unregistered).not.toHaveBeenCalled();

  disposable.dispose();

  expect(unregistered).toHaveBeenCalledWith(descriptor);
});

test('open and close toggle the panel state', () => {
  const provider = ChatProvider.getInstance();
  provider.registerChat({ id: 'acme.chat', name: 'Acme' }, trigger, panel);

  expect(provider.isOpen()).toBe(false);

  provider.open();
  expect(provider.isOpen()).toBe(true);

  provider.close();
  expect(provider.isOpen()).toBe(false);
});

test('open fires once; duplicate open is a no-op', () => {
  const provider = ChatProvider.getInstance();
  const opened = jest.fn();
  provider.onDidOpen(opened);
  provider.registerChat({ id: 'acme.chat', name: 'Acme' }, trigger, panel);

  provider.open();
  provider.open();

  expect(opened).toHaveBeenCalledTimes(1);
});

test('close fires once; duplicate close is a no-op', () => {
  const provider = ChatProvider.getInstance();
  const closed = jest.fn();
  provider.onDidClose(closed);
  provider.registerChat({ id: 'acme.chat', name: 'Acme' }, trigger, panel);

  provider.open();
  provider.close();
  provider.close();

  expect(closed).toHaveBeenCalledTimes(1);
});

test('open is a no-op when no chat is registered', () => {
  const provider = ChatProvider.getInstance();
  const opened = jest.fn();
  provider.onDidOpen(opened);

  provider.open();

  expect(provider.isOpen()).toBe(false);
  expect(opened).not.toHaveBeenCalled();
});

test('registering a second chat while open closes the panel', () => {
  const provider = ChatProvider.getInstance();
  const closed = jest.fn();
  provider.onDidClose(closed);
  jest.spyOn(console, 'warn').mockImplementation(() => {});

  provider.registerChat({ id: 'first.chat', name: 'First' }, trigger, panel);
  provider.open();
  provider.registerChat({ id: 'second.chat', name: 'Second' }, trigger, panel);

  expect(provider.isOpen()).toBe(false);
  expect(closed).toHaveBeenCalledTimes(1);
  jest.restoreAllMocks();
});

test('disposing the active chat while open closes the panel', () => {
  const provider = ChatProvider.getInstance();
  const closed = jest.fn();
  provider.onDidClose(closed);

  const disposable = provider.registerChat(
    { id: 'acme.chat', name: 'Acme' },
    trigger,
    panel,
  );
  provider.open();
  disposable.dispose();

  expect(provider.isOpen()).toBe(false);
  expect(closed).toHaveBeenCalledTimes(1);
});

test('a late registration does not inherit a stale open state', () => {
  const provider = ChatProvider.getInstance();
  const disposable = provider.registerChat(
    { id: 'acme.chat', name: 'Acme' },
    trigger,
    panel,
  );
  provider.open();
  disposable.dispose();

  provider.registerChat({ id: 'late.chat', name: 'Late' }, trigger, panel);

  expect(provider.isOpen()).toBe(false);
});

test('getDisplayMode defaults to floating', () => {
  expect(ChatProvider.getInstance().getDisplayMode()).toBe('floating');
});

test('setDisplayMode updates mode and fires event only on change', () => {
  const provider = ChatProvider.getInstance();
  const modeChanged = jest.fn();
  provider.onDidChangeDisplayMode(modeChanged);

  provider.setDisplayMode('floating');
  expect(modeChanged).not.toHaveBeenCalled();

  provider.setDisplayMode('panel');
  expect(provider.getDisplayMode()).toBe('panel');
  expect(modeChanged).toHaveBeenCalledWith('panel');
});

test('state reflects changes after registration and open', () => {
  const provider = ChatProvider.getInstance();

  expect(provider.getChat()).toBeUndefined();
  expect(provider.isOpen()).toBe(false);

  provider.registerChat({ id: 'acme.chat', name: 'Acme' }, trigger, panel);
  provider.open();

  expect(provider.isOpen()).toBe(true);
  expect(provider.getChat()?.id).toBe('acme.chat');
});

test('reset clears all state', () => {
  const provider = ChatProvider.getInstance();
  provider.registerChat({ id: 'acme.chat', name: 'Acme' }, trigger, panel);
  provider.open();
  provider.setDisplayMode('panel');

  provider.reset();

  expect(provider.getChat()).toBeUndefined();
  expect(provider.isOpen()).toBe(false);
  expect(provider.getDisplayMode()).toBe('floating');
});

test('a default chat is active until an extension registers one', () => {
  const provider = ChatProvider.getInstance();
  const warn = jest.spyOn(console, 'warn').mockImplementation(() => {});
  const registered: string[] = [];
  const unregistered: string[] = [];
  provider.onDidRegisterChat(c => registered.push(c.id));
  provider.onDidUnregisterChat(c => unregistered.push(c.id));

  provider.registerDefaultChat(
    { id: 'superset.chat', name: 'Built-in' },
    trigger,
    panel,
  );
  expect(provider.getChat()?.id).toBe('superset.chat');

  const extension = provider.registerChat(
    { id: 'acme.chat', name: 'Acme' },
    trigger,
    panel,
  );
  expect(provider.getChat()?.id).toBe('acme.chat');
  // Overriding the default is expected, not a conflict.
  expect(warn).not.toHaveBeenCalled();

  extension.dispose();
  expect(provider.getChat()?.id).toBe('superset.chat');
  expect(registered).toEqual(['superset.chat', 'acme.chat', 'superset.chat']);
  expect(unregistered).toEqual(['superset.chat', 'acme.chat']);
  warn.mockRestore();
});

test('a default chat registered after an extension does not displace it', () => {
  const provider = ChatProvider.getInstance();
  const registered: string[] = [];
  provider.onDidRegisterChat(c => registered.push(c.id));

  provider.registerChat({ id: 'acme.chat', name: 'Acme' }, trigger, panel);
  const builtin = provider.registerDefaultChat(
    { id: 'superset.chat', name: 'Built-in' },
    trigger,
    panel,
  );
  expect(provider.getChat()?.id).toBe('acme.chat');
  expect(registered).toEqual(['acme.chat']);

  builtin.dispose();
  expect(provider.getChat()?.id).toBe('acme.chat');
});

test('disposing the active default chat closes its panel', () => {
  const provider = ChatProvider.getInstance();
  const builtin = provider.registerDefaultChat(
    { id: 'superset.chat', name: 'Built-in' },
    trigger,
    panel,
  );
  provider.open();
  expect(provider.isOpen()).toBe(true);

  builtin.dispose();
  expect(provider.getChat()).toBeUndefined();
  expect(provider.isOpen()).toBe(false);
});
