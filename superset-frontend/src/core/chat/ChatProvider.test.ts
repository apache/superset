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
import { commands, resetContributions } from '../commands';
import { runExtensionFactory } from '../utils';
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

test.each([false, true])(
  'undoes changes before registerChat without persisting them (initially open: %s)',
  wasOpen => {
    const provider = ChatProvider.getInstance();
    const original = { id: 'original', name: 'Original' };
    provider.registerChat(original, trigger, panel);
    if (wasOpen) provider.open();
    const changed = jest.fn();
    provider.onDidChangeDisplayMode(changed);
    const observed = jest.fn();
    provider.subscribe(() =>
      observed(provider.isOpen(), provider.getDisplayMode()),
    );
    const write = jest.spyOn(Storage.prototype, 'setItem');
    const warn = jest.spyOn(console, 'warn').mockImplementation();
    try {
      expect(() =>
        runExtensionFactory(() => {
          provider.setDisplayMode('panel');
          if (wasOpen) provider.close();
          else provider.open();
          provider.registerChat(
            { id: 'broken', name: 'Broken' },
            () => null,
            () => null,
          );
          throw new Error('entry point failed');
        }),
      ).toThrow('entry point failed');

      expect(provider.getChat()).toBe(original);
      expect(provider.isOpen()).toBe(wasOpen);
      expect(provider.getDisplayMode()).toBe('floating');
      expect(changed.mock.calls).toEqual([['panel'], ['floating']]);
      expect(observed).toHaveBeenLastCalledWith(wasOpen, 'floating');
      expect(write).not.toHaveBeenCalled();
    } finally {
      write.mockRestore();
      warn.mockRestore();
    }
  },
);

test('rollback restores the open chat before notifying unregister and close listeners', () => {
  const provider = ChatProvider.getInstance();
  const original = { id: 'original', name: 'Original' };
  const failed = { id: 'broken', name: 'Broken' };
  provider.registerChat(original, trigger, panel);
  provider.open();
  // A host listener opens the replacement independently of its entry point.
  provider.onDidRegisterChat(chat => {
    if (chat === failed) provider.open();
  });
  const unregistered = jest.fn();
  provider.onDidUnregisterChat(chat => {
    if (chat === failed) {
      unregistered(
        provider.getChat(),
        provider.getTrigger(),
        provider.getPanel(),
        provider.isOpen(),
      );
    }
  });
  const closed = jest.fn();
  provider.onDidClose(() => closed(provider.getChat(), provider.isOpen()));
  const warn = jest.spyOn(console, 'warn').mockImplementation();
  try {
    expect(() =>
      runExtensionFactory(() => {
        provider.registerChat(
          failed,
          () => null,
          () => null,
        );
        throw new Error('entry point failed');
      }),
    ).toThrow('entry point failed');
    expect(unregistered).toHaveBeenCalledWith(original, trigger, panel, true);
    expect(closed).toHaveBeenCalledTimes(2);
    expect(closed).toHaveBeenLastCalledWith(original, true);
    expect(provider.isOpen()).toBe(true);
  } finally {
    warn.mockRestore();
  }
});

test('rolls back an extension command registered when a host listener opens the chat', () => {
  const provider = ChatProvider.getInstance();
  const host = { id: 'host.keep', title: 'Host', description: '' };
  const command = { id: 'ext.temp', title: 'Temp', description: '' };
  provider.onDidRegisterChat(() => {
    commands.registerCommand(host, () => 'host');
    provider.open();
  });

  try {
    expect(() =>
      runExtensionFactory(() => {
        provider.onDidOpen(() =>
          commands.registerCommand(command, () => 'ext'),
        );
        provider.registerChat({ id: 'temp', name: 'Temp' }, trigger, panel);
        expect(commands.getCommand(command.id)).toEqual(command);
        throw new Error('entry point failed');
      }),
    ).toThrow('entry point failed');

    expect(provider.getChat()).toBeUndefined();
    expect(commands.getCommand(host.id)).toEqual(host);
    expect(commands.getCommand(command.id)).toBeUndefined();
  } finally {
    resetContributions();
  }
});

test('rollback removes only the new subscription when a listener is reused', () => {
  const provider = ChatProvider.getInstance();
  const listener = jest.fn();
  const context = {};
  const chat = { id: 'temporary', name: 'Temporary' };
  provider.onDidUnregisterChat(listener);
  expect(() =>
    runExtensionFactory(() => {
      provider.onDidUnregisterChat(listener);
      provider.onDidUnregisterChat(listener, context);
      provider.registerChat(chat, trigger, panel).dispose();
      throw new Error('entry point failed');
    }),
  ).toThrow('entry point failed');

  // Disposing the temporary chat already emitted its unregistration.
  expect(listener.mock.contexts).toEqual([undefined, context]);
  provider.registerChat(chat, trigger, panel).dispose();
  expect(listener.mock.contexts).toEqual([undefined, context, undefined]);
});

test('a disposed override restores the previous chat without unregistering twice', () => {
  const provider = ChatProvider.getInstance();
  const original = { id: 'original', name: 'Original' };
  const temporary = { id: 'temp', name: 'Temp' };
  provider.registerChat(original, trigger, panel);
  provider.open();
  const unregistered = jest.fn();
  provider.onDidUnregisterChat(unregistered);
  const warn = jest.spyOn(console, 'warn').mockImplementation();
  try {
    expect(() =>
      runExtensionFactory(() => {
        provider.registerChat(temporary, trigger, panel).dispose();
        throw new Error('entry point failed');
      }),
    ).toThrow('entry point failed');
    expect(provider.getChat()).toBe(original);
    expect(provider.isOpen()).toBe(true);
    expect(unregistered.mock.calls).toEqual([[original], [temporary]]);
  } finally {
    warn.mockRestore();
  }
});

function expectReloadedOpenChat(mode: 'floating' | 'panel') {
  jest.isolateModules(() => {
    const { default: ReloadedProvider } =
      jest.requireActual<typeof import('./ChatProvider')>('./ChatProvider');
    const reloaded = ReloadedProvider.getInstance();
    expect(reloaded.isOpen()).toBe(true);
    expect(reloaded.getDisplayMode()).toBe(mode);
  });
}

test.each([false, true])(
  'persists only the surviving listener change after rollback (nested factory: %s)',
  nested => {
    const provider = ChatProvider.getInstance();
    provider.registerChat({ id: 'chat', name: 'Chat' }, trigger, panel);
    provider.onDidChangeDisplayMode(mode => {
      if (mode !== 'panel') return;
      if (nested) runExtensionFactory(() => provider.open());
      else provider.open();
    });
    const write = jest.spyOn(Storage.prototype, 'setItem');
    try {
      expect(() =>
        runExtensionFactory(() => {
          provider.setDisplayMode('panel');
          expect(write).not.toHaveBeenCalled();
          throw new Error('entry point failed');
        }),
      ).toThrow('entry point failed');
      expect(provider.isOpen()).toBe(true);
      expect(provider.getDisplayMode()).toBe('floating');
      expectReloadedOpenChat('floating');
      expect(write).toHaveBeenCalledTimes(1);
    } finally {
      write.mockRestore();
    }
  },
);

test('a successful activation persists only its final chat state', () => {
  const provider = ChatProvider.getInstance();
  const write = jest.spyOn(Storage.prototype, 'setItem');
  try {
    runExtensionFactory(() => {
      provider.registerChat({ id: 'chat', name: 'Chat' }, trigger, panel);
      provider.setDisplayMode('panel');
      provider.open();
      expect(write).not.toHaveBeenCalled();
    });
    expect(write).toHaveBeenCalledTimes(1);
    expectReloadedOpenChat('panel');
  } finally {
    write.mockRestore();
  }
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
