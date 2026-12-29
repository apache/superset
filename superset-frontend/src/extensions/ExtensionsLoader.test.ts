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
import { forwardRef } from 'react';
import { SupersetClient } from '@superset-ui/core';
import { logging } from '@apache-superset/core/utils';
import { canvas, getWidgetRenderer } from 'src/core/canvas';
import { chat } from 'src/core/chat';
import ChatProvider from 'src/core/chat/ChatProvider';
import { commands } from 'src/core/commands';
import { deferredWrites, hasDeferralOracle } from 'src/core/deferredWrites';
import { editors } from 'src/core/editors';
import { menus } from 'src/core/menus';
import { onExtensionFailure } from 'src/core/utils';
import { views } from 'src/core/views';
import ExtensionsLoader, { LoadedExtension } from './ExtensionsLoader';
import type { Namespaces } from './Namespaces';

const mockApplicationRoot = jest.fn<string, []>(() => '');

jest.mock('src/utils/getBootstrapData', () => {
  const actual = jest.requireActual<
    typeof import('src/utils/getBootstrapData')
  >('src/utils/getBootstrapData');
  return {
    __esModule: true,
    ...actual,
    applicationRoot: () => mockApplicationRoot(),
  };
});

function createMockExtension(
  overrides: Partial<LoadedExtension> = {},
): LoadedExtension {
  return {
    id: 'test-extension',
    name: 'Test Extension',
    description: 'A test extension',
    version: '1.0.0',
    dependencies: [],
    remoteEntry: '',
    ...overrides,
  };
}

// Simulate what real webpack does when __webpack_init_sharing__ runs: it
// registers the host's own eagerly-provided @apache-superset/core versions
// into the share scope.
function mockWebpackSharing(
  coreVersions: Record<string, WebpackSharedScopeModule> = {},
) {
  globalThis.__webpack_share_scopes__ = { default: {} };
  globalThis.__webpack_init_sharing__ = jest.fn().mockImplementation(() => {
    globalThis.__webpack_share_scopes__.default['@apache-superset/core'] =
      coreVersions;
    return Promise.resolve();
  });
}

function cleanupWebpackSharing() {
  delete (globalThis as { __webpack_init_sharing__?: unknown })
    .__webpack_init_sharing__;
  delete (globalThis as { __webpack_share_scopes__?: unknown })
    .__webpack_share_scopes__;
}

// Intercept script element creation so onload fires synchronously in jsdom.
function mockRemoteEntryLoad() {
  return jest
    .spyOn(document.head, 'appendChild')
    .mockImplementation((el: Node) => {
      if (el instanceof HTMLScriptElement && el.onload) {
        (el as HTMLScriptElement).onload!(new Event('load'));
      }
      return el;
    });
}

beforeEach(() => {
  (ExtensionsLoader as unknown as { instance?: ExtensionsLoader }).instance =
    undefined;
  mockApplicationRoot.mockReturnValue('');
  // Reset window.superset to a base object before each test, including a
  // shared singleton (commands) to verify identity is preserved across
  // per-extension scoped copies.
  window.superset = {
    canvas,
    chat,
    commands,
    deferredWrites,
    editors,
    menus,
    views,
    extensions: {
      getContext: () => {
        throw new Error('No extension context');
      },
      getExtension: () => undefined,
      getAllExtensions: () => [],
    },
  } as unknown as Namespaces;
});

/**
 * Capture the src attribute of the remote-entry script element and trigger
 * its onerror handler so loadModule short-circuits without webpack module
 * federation globals.
 */
function captureRemoteEntryScript(): {
  getSrc: () => string | null;
  restore: () => void;
} {
  let capturedSrc: string | null = null;
  const appendChildSpy = jest
    .spyOn(document.head, 'appendChild')
    .mockImplementation((element: Node) => {
      if (element instanceof HTMLScriptElement) {
        capturedSrc = element.getAttribute('src');
        if (element.onerror) {
          const errorHandler = element.onerror;
          setTimeout(() => {
            errorHandler('Script load halted by test');
          }, 0);
        }
      }
      return element;
    });
  return {
    getSrc: () => capturedSrc,
    restore: () => appendChildSpy.mockRestore(),
  };
}

test('creates a singleton instance', () => {
  const instance1 = ExtensionsLoader.getInstance();
  const instance2 = ExtensionsLoader.getInstance();
  expect(instance1).toBe(instance2);
});

test('returns empty array when no extensions registered', () => {
  const loader = ExtensionsLoader.getInstance();
  expect(loader.getExtensions()).toEqual([]);
});

test('stores extension after initialization', async () => {
  const loader = ExtensionsLoader.getInstance();
  const ext = createMockExtension({ id: 'my-ext' });
  await loader.initializeExtension(ext);
  expect(loader.getExtension('my-ext')).toEqual(ext);
});

test('returns undefined for non-existent extension', () => {
  const loader = ExtensionsLoader.getInstance();
  expect(loader.getExtension('nonexistent')).toBeUndefined();
});

test('stores multiple extensions', async () => {
  const loader = ExtensionsLoader.getInstance();
  await loader.initializeExtension(createMockExtension({ id: 'ext-1' }));
  await loader.initializeExtension(createMockExtension({ id: 'ext-2' }));
  expect(loader.getExtensions()).toHaveLength(2);
  expect(loader.getExtension('ext-1')).toBeDefined();
  expect(loader.getExtension('ext-2')).toBeDefined();
});

test('initializes extension without remoteEntry', async () => {
  const loader = ExtensionsLoader.getInstance();
  const ext = createMockExtension({ id: 'local-ext', remoteEntry: '' });
  await loader.initializeExtension(ext);
  expect(loader.getExtension('local-ext')).toEqual(ext);
});

test('handles initialization errors gracefully', async () => {
  const loader = ExtensionsLoader.getInstance();
  const errorSpy = jest.spyOn(logging, 'error').mockImplementation();

  // Intercept script element creation so onerror fires in jsdom
  const appendChildSpy = jest
    .spyOn(document.head, 'appendChild')
    .mockImplementation((element: Node) => {
      if (element instanceof HTMLScriptElement && element.onerror) {
        setTimeout(() => {
          (element.onerror as any)('Script load error');
        }, 0);
      }
      return element;
    });

  const ext = createMockExtension({
    id: 'broken-ext',
    remoteEntry: 'http://broken-url/remoteEntry.js',
  });

  await loader.initializeExtension(ext);

  expect(errorSpy).toHaveBeenCalledWith(
    expect.stringContaining('Failed to initialize extension'),
    expect.anything(),
  );
  // Extension should not be stored on failure
  expect(loader.getExtension('broken-ext')).toBeUndefined();

  errorSpy.mockRestore();
  appendChildSpy.mockRestore();
});

test('logs success after initializeExtensions completes', async () => {
  const loader = ExtensionsLoader.getInstance();
  const infoSpy = jest.spyOn(logging, 'info').mockImplementation();
  jest.spyOn(SupersetClient, 'get').mockResolvedValue({
    json: { result: [] },
  } as any);

  const failed = await loader.initializeExtensions();

  expect(failed).toEqual([]);
  expect(infoSpy).toHaveBeenCalledWith('Extensions initialized successfully.');

  infoSpy.mockRestore();
});

test('logs partial failure count when some extensions fail to initialize', async () => {
  const loader = ExtensionsLoader.getInstance();
  const infoSpy = jest.spyOn(logging, 'info').mockImplementation();
  jest.spyOn(SupersetClient, 'get').mockResolvedValue({
    json: {
      result: [
        createMockExtension({ id: 'good-ext', remoteEntry: '' }),
        createMockExtension({
          id: 'broken-ext',
          name: 'Broken Extension',
          remoteEntry: 'http://broken-url/remoteEntry.js',
        }),
      ],
    },
  } as any);
  const appendChildSpy = jest
    .spyOn(document.head, 'appendChild')
    .mockImplementation((element: Node) => {
      if (element instanceof HTMLScriptElement && element.onerror) {
        setTimeout(() => {
          (element.onerror as any)('Script load error');
        }, 0);
      }
      return element;
    });

  const failed = await loader.initializeExtensions();

  // The names of the failed extensions are handed back so the caller can
  // surface the partial failure to the user.
  expect(failed).toEqual(['Broken Extension']);
  expect(infoSpy).toHaveBeenCalledWith(
    expect.stringContaining('1 of 2 extension(s) failing'),
  );
  expect(loader.getExtension('good-ext')).toBeDefined();
  expect(loader.getExtension('broken-ext')).toBeUndefined();

  infoSpy.mockRestore();
  appendChildSpy.mockRestore();
});

test('each extension gets an isolated getContext via module federation custom scope', async () => {
  const loader = ExtensionsLoader.getInstance();

  // Capture the scoped @apache-superset/core instance each container receives
  const capturedCoreModules: Array<typeof import('@apache-superset/core')> = [];

  const makeContainer = () => ({
    init: jest.fn().mockImplementation(async (scope: WebpackSharedScope) => {
      // Simulate what a real container does: resolve the module from the scope
      const moduleFactory = await scope['@apache-superset/core']['0.1.0'].get();
      capturedCoreModules.push(
        moduleFactory() as typeof import('@apache-superset/core'),
      );
    }),
    get: jest.fn().mockResolvedValue(() => {}),
  });

  const appendChildSpy = mockRemoteEntryLoad();

  // Simulate what real webpack does when __webpack_init_sharing__ runs:
  // it registers the host's own eagerly-provided @apache-superset/core
  // into the share scope under its resolved version key.
  mockWebpackSharing({
    '0.1.0': {
      get: () => Promise.resolve(() => ({})),
      loaded: true,
      eager: true,
    },
  });

  const ext1 = createMockExtension({
    id: 'org.ext1',
    remoteEntry: 'http://ext1/remoteEntry.js',
  });
  const ext2 = createMockExtension({
    id: 'org.ext2',
    remoteEntry: 'http://ext2/remoteEntry.js',
  });

  (window as any).airbnb_ext1 = makeContainer();
  (window as any).airbnb_ext2 = makeContainer();

  await Promise.all([
    loader.initializeExtension({
      ...ext1,
      moduleFederationName: 'airbnb_ext1',
    }),
    loader.initializeExtension({
      ...ext2,
      moduleFederationName: 'airbnb_ext2',
    }),
  ]);

  expect(capturedCoreModules).toHaveLength(2);
  // Each container received a different @apache-superset/core instance
  expect(capturedCoreModules[0]).not.toBe(capturedCoreModules[1]);
  // Each instance has getContext bound to the right extension
  expect(capturedCoreModules[0].extensions.getContext().extension.id).toBe(
    'org.ext1',
  );
  expect(capturedCoreModules[1].extensions.getContext().extension.id).toBe(
    'org.ext2',
  );
  // Shared APIs are the same underlying objects
  expect(capturedCoreModules[0].commands).toBe(capturedCoreModules[1].commands);

  appendChildSpy.mockRestore();
  cleanupWebpackSharing();
});

/** Run the remote entry point against the core module supplied by the loader. */
async function loadRemote(id: string, evaluate: (api: Namespaces) => void) {
  const script = mockRemoteEntryLoad();
  mockWebpackSharing({ '0.1.0': { get: async () => () => ({}) } });
  let core: Namespaces;
  const container: WebpackFederationContainer = {
    async init(scope) {
      const getCore = await scope['@apache-superset/core']['0.1.0'].get();
      core = getCore() as Namespaces;
    },
    get: async () => () => evaluate(core),
  };
  Object.assign(window, { [id]: container });
  try {
    return await ExtensionsLoader.getInstance().initializeExtension(
      createMockExtension({ id, remoteEntry: '/remoteEntry.js' }),
    );
  } finally {
    Reflect.deleteProperty(window, id);
    script.mockRestore();
    cleanupWebpackSharing();
  }
}

test.each([false, true])(
  'rolls back a failed chat registration (existing provider: %s)',
  async existing => {
    const provider = ChatProvider.getInstance();
    const original = { id: 'original', name: 'Original' };
    const trigger = () => null;
    const panel = () => null;
    const error = new Error('entry point failed');
    const logged = jest.spyOn(logging, 'error').mockImplementation();
    const warn = jest.spyOn(console, 'warn').mockImplementation();
    try {
      if (existing) {
        await loadRemote('good', api => {
          api.chat.registerChat(original, trigger, panel);
          api.chat.open();
        });
      }
      const loaded = await loadRemote('broken', api => {
        api.chat.registerChat(
          { id: 'broken', name: 'Broken' },
          () => null,
          () => null,
        );
        api.chat.setDisplayMode('panel');
        throw error;
      });
      expect(loaded).toBe(false);
      expect(logged).toHaveBeenCalledWith(expect.any(String), error);
      const loadedIds = ExtensionsLoader.getInstance()
        .getExtensions()
        .map(ext => ext.id);
      expect(loadedIds).toEqual(existing ? ['good'] : []);
      expect(provider.getChat()).toBe(existing ? original : undefined);
      expect(provider.getTrigger()).toBe(existing ? trigger : undefined);
      expect(provider.getPanel()).toBe(existing ? panel : undefined);
      expect(provider.isOpen()).toBe(existing);
      expect(provider.getDisplayMode()).toBe('floating');
    } finally {
      provider.reset();
      logged.mockRestore();
      warn.mockRestore();
    }
  },
);

test.each([false, true])(
  "a failed extension keeps another extension's listener registration (same command id: %s)",
  async sameId => {
    const command = { id: 'healthy.run', title: 'Run', description: '' };
    const disposables: Array<{ dispose: () => void }> = [];
    const logged = jest.spyOn(logging, 'error').mockImplementation();
    const warn = jest.spyOn(logging, 'warn').mockImplementation();
    try {
      await loadRemote('healthy', api => {
        disposables.push(
          api.views.onDidRegisterView(() => {
            disposables.push(
              api.commands.registerCommand(command, () => 'healthy'),
            );
          }),
        );
      });
      const loaded = await loadRemote('broken', api => {
        if (sameId) {
          api.commands.registerCommand(
            { ...command, title: 'Broken' },
            () => 'broken',
          );
        }
        api.views.registerView(
          { id: 'x', name: 'X' },
          'sqllab.panels',
          () => null,
        );
        throw new Error('entry point failed');
      });

      expect(loaded).toBe(false);
      expect(views.getViews('sqllab.panels')).toBeUndefined();
      expect(commands.getCommand(command.id)).toBe(command);
      await expect(commands.executeCommand(command.id)).resolves.toBe(
        'healthy',
      );
    } finally {
      disposables.forEach(item => item.dispose());
      logged.mockRestore();
      warn.mockRestore();
    }
  },
);

// Verify the factory reached the intended throw. The loader also catches
// unexpected errors in the setup, which would otherwise look like a rollback.
async function failAfter(evaluate: (api: Namespaces) => void) {
  const failure = new Error('entry point failed');
  const warn = jest.spyOn(logging, 'warn').mockImplementation();
  const logged = jest.spyOn(logging, 'error').mockImplementation();
  try {
    const loaded = await loadRemote('broken', api => {
      evaluate(api);
      throw failure;
    });
    expect(loaded).toBe(false);
    expect(logged).toHaveBeenCalledWith(expect.any(String), failure);
  } finally {
    warn.mockRestore();
    logged.mockRestore();
  }
}

test.each([false, true])(
  'restores a moved view alongside a sibling contribution (disposed early: %s)',
  async disposeEarly => {
    const x = { id: 'x', name: 'X' };
    const y = { id: 'y', name: 'Y' };
    const component = () => null;
    const original = views.registerView(x, 'A', component);
    let sibling: { dispose: () => void } | undefined;
    const listener = views.onDidRegisterView(({ location }) => {
      if (location === 'B') sibling = views.registerView(y, 'A', component);
    });
    try {
      await failAfter(api => {
        const moved = api.views.registerView(x, 'B', component);
        if (disposeEarly) moved.dispose();
      });
      expect(views.getViews('A')).toEqual([x, y]);
      expect(views.getViews('B')).toBeUndefined();
    } finally {
      listener.dispose();
      sibling?.dispose();
      original.dispose();
    }
  },
);

test.each(['none', 'before', 'after'])(
  'restores an early-disposed command unless a sibling took its id (%s)',
  async replacement => {
    const original = { id: 'run', title: 'Original', description: '' };
    const sibling = { ...original, title: 'Sibling' };
    const disposables = [commands.registerCommand(original, () => 'original')];
    disposables.push(
      views.onDidRegisterView(() => {
        disposables.push(commands.registerCommand(sibling, () => 'sibling'));
      }),
    );
    try {
      await failAfter(api => {
        const temporary = api.commands.registerCommand(
          { ...original, title: 'Temporary' },
          () => 'temporary',
        );
        const trigger = () =>
          api.views.registerView(
            { id: 'trigger', name: 'Trigger' },
            'A',
            () => null,
          );
        if (replacement === 'before') trigger();
        temporary.dispose();
        expect(api.commands.getCommand(original.id)).toBe(
          replacement === 'before' ? sibling : undefined,
        );
        if (replacement === 'after') trigger();
      });
      expect(commands.getCommand(original.id)).toBe(
        replacement === 'none' ? original : sibling,
      );
      await expect(commands.executeCommand(original.id)).resolves.toBe(
        replacement === 'none' ? 'original' : 'sibling',
      );
    } finally {
      disposables.forEach(item => item.dispose());
    }
  },
);

test.each([false, true])(
  'early disposal restores the renderer and only live editor bindings (original disposed: %s)',
  async disposeOriginal => {
    const component = () => null;
    const editor = {
      id: 'original',
      name: 'Original',
      languages: ['sql' as const],
    };
    const renderer = canvas.registerWidgetRenderer('widget', component);
    const original = editors.registerEditor(editor, forwardRef(component));
    const listener = editors.onDidRegisterEditor(() => {
      if (disposeOriginal) original.dispose();
    });
    try {
      await failAfter(api => {
        api.canvas.registerWidgetRenderer('widget', () => null).dispose();
        api.editors
          .registerEditor(
            { ...editor, id: 'temporary', languages: ['sql', 'json'] },
            forwardRef(component),
          )
          .dispose();
      });
      expect(getWidgetRenderer('widget')).toBe(component);
      expect(editors.getEditor('sql')?.editor).toBe(
        disposeOriginal ? undefined : editor,
      );
      expect(editors.hasEditor('sql')).toBe(!disposeOriginal);
      expect(editors.hasEditor('json')).toBe(false);
    } finally {
      listener.dispose();
      original.dispose();
      renderer.dispose();
    }
  },
);

test('a listener can fill slots vacated by a failing extension', async () => {
  const component = () => null;
  const sibling = { id: 'sibling', name: 'Sibling' };
  const oracle = { wouldDefer: async () => ({}) };
  const disposables: Array<{ dispose: () => void }> = [];
  const listener = views.onDidRegisterView(() => {
    disposables.push(
      chat.registerChat(sibling, component, component),
      deferredWrites.registerOracle(oracle),
    );
  });
  try {
    await failAfter(api => {
      const temporary = api.chat.registerChat(
        { id: 'temp', name: 'Temp' },
        component,
        component,
      );
      api.chat.open();
      api.chat.close();
      temporary.dispose();
      api.deferredWrites
        .registerOracle({ wouldDefer: async () => ({}) })
        .dispose();
      api.views.registerView(
        { id: 'trigger', name: 'Trigger' },
        'A',
        component,
      );
    });
    expect(chat.getChat()).toBe(sibling);
    expect(chat.isOpen()).toBe(false);
    expect(hasDeferralOracle()).toBe(true);
  } finally {
    listener.dispose();
    disposables.forEach(item => item.dispose());
  }
});

test('a failed extension rolls back its own listener after a foreign listener throws', async () => {
  const command = { id: 'broken.run', title: 'Run', description: '' };
  const foreign = views.onDidRegisterView(() => {
    throw new Error('listener failed');
  });
  const logged = jest.spyOn(logging, 'error').mockImplementation();
  const registered = jest.fn();
  try {
    const loaded = await loadRemote('broken', api => {
      api.views.onDidRegisterView(() => {
        api.commands.registerCommand(command, () => 'broken');
        registered();
      });
      api.views.registerView(
        { id: 'x', name: 'X' },
        'sqllab.panels',
        () => null,
      );
      throw new Error('entry point failed');
    });

    expect(loaded).toBe(false);
    expect(registered).toHaveBeenCalledTimes(1);
    expect(commands.getCommand(command.id)).toBeUndefined();
  } finally {
    foreign.dispose();
    logged.mockRestore();
  }
});

test('a failed restore keeps the original error and does not stop rollback', async () => {
  const failed = new Error('entry point failed');
  const cleanup = new Error('cleanup failed');
  const restored = jest.fn();
  const logged = jest.spyOn(logging, 'error').mockImplementation();
  try {
    await loadRemote('broken', () => {
      onExtensionFailure(restored);
      onExtensionFailure(() => {
        throw cleanup;
      });
      throw failed;
    });
    expect(restored).toHaveBeenCalledTimes(1);
    expect(logged).toHaveBeenCalledWith(expect.any(String), cleanup);
    expect(logged).toHaveBeenLastCalledWith(expect.any(String), failed);
  } finally {
    logged.mockRestore();
  }
});

test('a rejected view rolls back earlier contributions and subscriptions', async () => {
  const component = () => null;
  const command = { id: 'run', title: 'Run', description: '' };
  const view = { id: 'tools', name: 'Tools' };
  const editor = {
    id: 'original',
    name: 'Original',
    languages: ['sql' as const],
  };
  const unregistered = jest.fn();
  const original = [
    commands.registerCommand(command, () => 'original'),
    views.registerView(view, views.PAGE_LOCATION, component),
    editors.registerEditor(editor, forwardRef(component)),
    canvas.registerWidgetRenderer('widget', component),
  ];
  const logged = jest.spyOn(logging, 'error').mockImplementation();
  const warn = jest.spyOn(logging, 'warn').mockImplementation();
  try {
    const loaded = await loadRemote('broken', api => {
      api.commands.registerCommand(command, () => 'first');
      api.commands.registerCommand(
        { ...command, title: 'Other' },
        () => 'second',
      );
      api.views.onDidUnregisterView(unregistered);
      api.views.registerView(view, 'sqllab.panels', component);
      api.editors.registerEditor(
        { ...editor, id: 'broken', languages: ['sql', 'json'] },
        forwardRef(component),
      );
      api.canvas.registerWidgetRenderer('widget', () => null);
      api.menus.registerMenuItem(
        { page: view.id },
        menus.NAVBAR_LOCATION,
        'primary',
      );
      api.deferredWrites.registerOracle({ wouldDefer: async () => ({}) });
      api.views.registerView(
        { ...view, id: 'bad/path' },
        views.PAGE_LOCATION,
        component,
      );
    });
    expect(loaded).toBe(false);
    expect(logged).toHaveBeenCalledWith(
      expect.any(String),
      expect.objectContaining({
        message: expect.stringContaining('bad/path'),
      }),
    );
    await expect(commands.executeCommand(command.id)).resolves.toBe('original');
    expect(commands.getCommand(command.id)).toBe(command);
    expect(views.getViews(views.PAGE_LOCATION)).toEqual([view]);
    expect(views.getViews('sqllab.panels')).toBeUndefined();
    expect(editors.getEditor('sql')?.editor).toBe(editor);
    expect(editors.getEditor('json')).toBeUndefined();
    expect(getWidgetRenderer('widget')).toBe(component);
    expect(menus.getMenu(menus.NAVBAR_LOCATION)).toBeUndefined();
    expect(hasDeferralOracle()).toBe(false);
    views
      .registerView({ ...view, id: 'later' }, 'sqllab.panels', component)
      .dispose();
    expect(unregistered).not.toHaveBeenCalled();
  } finally {
    original.forEach(item => item.dispose());
    logged.mockRestore();
    warn.mockRestore();
  }
});

test('throws when the container is missing from window', async () => {
  const loader = ExtensionsLoader.getInstance();
  const errorSpy = jest.spyOn(logging, 'error').mockImplementation();
  const appendChildSpy = mockRemoteEntryLoad();
  mockWebpackSharing({
    '0.1.0': { get: () => Promise.resolve(() => ({})) },
  });

  const ext = createMockExtension({
    id: 'missing-container-ext',
    remoteEntry: 'http://ext/remoteEntry.js',
    moduleFederationName: 'nonexistent_container',
  });

  const succeeded = await loader.initializeExtension(ext);

  expect(succeeded).toBe(false);
  expect(errorSpy).toHaveBeenCalledWith(
    expect.stringContaining('Failed to initialize extension'),
    expect.objectContaining({
      message: expect.stringContaining(
        'Extension container "nonexistent_container" was not found',
      ),
    }),
  );

  errorSpy.mockRestore();
  appendChildSpy.mockRestore();
  cleanupWebpackSharing();
});

test('throws when the container does not expose init/get', async () => {
  const loader = ExtensionsLoader.getInstance();
  const errorSpy = jest.spyOn(logging, 'error').mockImplementation();
  const appendChildSpy = mockRemoteEntryLoad();
  mockWebpackSharing({
    '0.1.0': { get: () => Promise.resolve(() => ({})) },
  });

  (window as any).malformed_container = { init: jest.fn() }; // missing `get`

  const ext = createMockExtension({
    id: 'malformed-container-ext',
    remoteEntry: 'http://ext/remoteEntry.js',
    moduleFederationName: 'malformed_container',
  });

  const succeeded = await loader.initializeExtension(ext);

  expect(succeeded).toBe(false);
  expect(errorSpy).toHaveBeenCalledWith(
    expect.stringContaining('Failed to initialize extension'),
    expect.objectContaining({
      message: expect.stringContaining(
        'does not expose the expected Module Federation runtime',
      ),
    }),
  );

  errorSpy.mockRestore();
  appendChildSpy.mockRestore();
  delete (window as any).malformed_container;
  cleanupWebpackSharing();
});

test('throws when the host @apache-superset/core version cannot be resolved', async () => {
  const loader = ExtensionsLoader.getInstance();
  const errorSpy = jest.spyOn(logging, 'error').mockImplementation();
  const appendChildSpy = mockRemoteEntryLoad();
  // No '@apache-superset/core' entry gets registered in the share scope.
  mockWebpackSharing();

  (window as any).unresolved_version_container = {
    init: jest.fn(),
    get: jest.fn().mockResolvedValue(() => {}),
  };

  const ext = createMockExtension({
    id: 'unresolved-version-ext',
    remoteEntry: 'http://ext/remoteEntry.js',
    moduleFederationName: 'unresolved_version_container',
  });

  const succeeded = await loader.initializeExtension(ext);

  expect(succeeded).toBe(false);
  expect(errorSpy).toHaveBeenCalledWith(
    expect.stringContaining('Failed to initialize extension'),
    expect.objectContaining({
      message: expect.stringContaining(
        "Could not resolve the host's @apache-superset/core version",
      ),
    }),
  );

  errorSpy.mockRestore();
  appendChildSpy.mockRestore();
  delete (window as any).unresolved_version_container;
  cleanupWebpackSharing();
});

// Subdirectory regression (gap review 2026-06-10): the backend emits a
// router-relative remoteEntry URL; assigning it raw to `script.src` resolved
// it against the domain root, 404ing every extension under a subdirectory
// deployment.
test('prefixes a router-relative remoteEntry with the application root', async () => {
  mockApplicationRoot.mockReturnValue('/superset');
  const loader = ExtensionsLoader.getInstance();
  const errorSpy = jest.spyOn(logging, 'error').mockImplementation();
  const script = captureRemoteEntryScript();

  await loader.initializeExtension(
    createMockExtension({
      id: 'sub-ext',
      remoteEntry: '/api/v1/extensions/pub/sub-ext/remoteEntry.js',
    }),
  );

  expect(script.getSrc()).toBe(
    '/superset/api/v1/extensions/pub/sub-ext/remoteEntry.js',
  );

  errorSpy.mockRestore();
  script.restore();
});

test('leaves the remoteEntry unprefixed on root deployments', async () => {
  const loader = ExtensionsLoader.getInstance();
  const errorSpy = jest.spyOn(logging, 'error').mockImplementation();
  const script = captureRemoteEntryScript();

  await loader.initializeExtension(
    createMockExtension({
      id: 'root-ext',
      remoteEntry: '/api/v1/extensions/pub/root-ext/remoteEntry.js',
    }),
  );

  expect(script.getSrc()).toBe(
    '/api/v1/extensions/pub/root-ext/remoteEntry.js',
  );

  errorSpy.mockRestore();
  script.restore();
});

test('passes an absolute remoteEntry URL through unchanged', async () => {
  mockApplicationRoot.mockReturnValue('/superset');
  const loader = ExtensionsLoader.getInstance();
  const errorSpy = jest.spyOn(logging, 'error').mockImplementation();
  const script = captureRemoteEntryScript();

  await loader.initializeExtension(
    createMockExtension({
      id: 'cdn-ext',
      remoteEntry: 'https://cdn.example.com/remoteEntry.js',
    }),
  );

  expect(script.getSrc()).toBe('https://cdn.example.com/remoteEntry.js');

  errorSpy.mockRestore();
  script.restore();
});

test('logs error and rejects when initializeExtensions fails', async () => {
  const loader = ExtensionsLoader.getInstance();
  const errorSpy = jest.spyOn(logging, 'error').mockImplementation();
  const fetchError = new Error('Network error');
  jest.spyOn(SupersetClient, 'get').mockRejectedValue(fetchError);

  await expect(loader.initializeExtensions()).rejects.toThrow('Network error');

  expect(errorSpy).toHaveBeenCalledWith(
    'Error setting up extensions:',
    fetchError,
  );

  errorSpy.mockRestore();
});

test('marks ready when initializeExtensions resolves', async () => {
  const loader = ExtensionsLoader.getInstance();
  jest.spyOn(SupersetClient, 'get').mockResolvedValue({
    json: { result: [] },
  } as unknown as Awaited<ReturnType<typeof SupersetClient.get>>);
  const listener = jest.fn();
  loader.onReady(listener);

  expect(loader.isReady()).toBe(false);
  await loader.initializeExtensions();
  await Promise.resolve();

  expect(loader.isReady()).toBe(true);
  expect(listener).toHaveBeenCalledTimes(1);
});

test('marks ready when initializeExtensions rejects', async () => {
  const loader = ExtensionsLoader.getInstance();
  jest.spyOn(logging, 'error').mockImplementation();
  jest.spyOn(SupersetClient, 'get').mockRejectedValue(new Error('boom'));
  const listener = jest.fn();
  loader.onReady(listener);

  await expect(loader.initializeExtensions()).rejects.toThrow('boom');
  await Promise.resolve();

  expect(loader.isReady()).toBe(true);
  expect(listener).toHaveBeenCalledTimes(1);
});

test('marks ready after the timeout when an extension never settles', async () => {
  jest.useFakeTimers();
  try {
    const loader = ExtensionsLoader.getInstance();
    jest.spyOn(SupersetClient, 'get').mockReturnValue(new Promise(() => {}));
    const listener = jest.fn();
    loader.onReady(listener);

    loader.initializeExtensions();
    expect(loader.isReady()).toBe(false);

    jest.advanceTimersByTime(5000);

    expect(loader.isReady()).toBe(true);
    expect(listener).toHaveBeenCalledTimes(1);
  } finally {
    jest.useRealTimers();
  }
});
