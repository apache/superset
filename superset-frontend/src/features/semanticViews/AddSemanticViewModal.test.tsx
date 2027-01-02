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
import getBootstrapData from 'src/utils/getBootstrapData';
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  userEvent,
} from 'spec/helpers/testing-library';
import { StrictMode } from 'react';
import { SupersetClient } from '@superset-ui/core';

import {
  largeMetricEnum,
  largeRuntimeSchema,
} from 'src/features/semanticLayers/testFixtures';

import AddSemanticViewModal, {
  reconcileDynamicFieldValues,
} from './AddSemanticViewModal';
import { SCHEMA_REFRESH_DEBOUNCE_MS } from '../semanticLayers/jsonFormsHelpers';

jest.mock('@superset-ui/core', () => ({
  ...jest.requireActual('@superset-ui/core'),
  SupersetClient: {
    ...jest.requireActual('@superset-ui/core').SupersetClient,
    get: jest.fn(),
    post: jest.fn(),
  },
}));

let mockSemanticDocsUrl: unknown;
jest.mock('src/utils/getBootstrapData', () => ({
  __esModule: true,
  ...jest.requireActual('src/utils/getBootstrapData'),
  default: jest.fn(jest.requireActual('src/utils/getBootstrapData').default),
}));

const mockedGet = SupersetClient.get as jest.Mock;
const mockedPost = SupersetClient.post as jest.Mock;

const createProps = () => ({
  show: true,
  onHide: jest.fn(),
  onSuccess: jest.fn(),
  addDangerToast: jest.fn(),
  addSuccessToast: jest.fn(),
});

const selectOption = async (name: string, optionLabel: string) => {
  const select = await screen.findByRole('combobox', { name });
  await userEvent.click(select);
  await userEvent.click(await screen.findByText(optionLabel));
};

beforeEach(() => {
  mockSemanticDocsUrl = undefined;
  jest.mocked(getBootstrapData).mockImplementation(() => {
    const bootstrap = jest
      .requireActual('src/utils/getBootstrapData')
      .default();
    return {
      ...bootstrap,
      common: {
        ...bootstrap.common,
        conf: {
          ...bootstrap.common.conf,
          SEMANTIC_LAYER_DOCUMENTATION_URL: mockSemanticDocsUrl,
        },
      },
    };
  });
  mockedGet.mockReset();
  mockedPost.mockReset();
});

afterEach(() => {
  jest.useRealTimers();
});

test.each([
  ['selects a just-connected layer once the list loads', 'layer-2', true],
  ['ignores an initial layer that is not in the list', 'missing', false],
])('%s', async (_, initialLayerUuid, selects) => {
  mockedGet.mockResolvedValue({
    json: {
      result: [
        { uuid: 'layer-1', name: 'First layer' },
        { uuid: 'layer-2', name: 'New layer' },
      ],
    },
  });
  mockedPost.mockImplementation(({ endpoint }: { endpoint: string }) =>
    Promise.resolve({
      json: {
        result: endpoint.endsWith('/views') ? [] : { properties: {} },
      },
    }),
  );
  render(
    <AddSemanticViewModal
      {...createProps()}
      initialLayerUuid={initialLayerUuid}
    />,
  );
  const select = await screen.findByRole('combobox', {
    name: 'Semantic layer',
  });
  await waitFor(() => expect(select).toBeEnabled());
  if (selects) {
    await waitFor(() =>
      expect(select.closest('.ant-select')).toHaveTextContent('New layer'),
    );
    expect(mockedPost).toHaveBeenCalledWith({
      endpoint: '/api/v1/semantic_layer/layer-2/schema/runtime',
      jsonPayload: {},
    });
  } else {
    expect(select.closest('.ant-select')).not.toHaveTextContent('New layer');
    expect(mockedPost).not.toHaveBeenCalled();
  }
});

test('loads layers on open and adds selected semantic views', async () => {
  mockedGet.mockResolvedValue({
    json: {
      result: [{ uuid: 'layer-1', name: 'Snowflake SL' }],
    },
  });

  mockedPost.mockImplementation(({ endpoint }: { endpoint: string }) => {
    if (endpoint === '/api/v1/semantic_layer/layer-1/schema/runtime') {
      return Promise.resolve({ json: { result: { properties: {} } } });
    }
    if (endpoint === '/api/v1/semantic_layer/layer-1/views') {
      return Promise.resolve({
        json: {
          result: [
            { name: 'orders', already_added: false },
            { name: 'customers', already_added: true },
          ],
        },
      });
    }
    if (endpoint === '/api/v1/semantic_view/') {
      return Promise.resolve({
        json: {
          result: {
            created: [{ uuid: 'view-1', name: 'orders' }],
          },
        },
      });
    }
    return Promise.reject(new Error(`Unexpected endpoint: ${endpoint}`));
  });

  const props = createProps();
  render(<AddSemanticViewModal {...props} />);

  await waitFor(() => {
    expect(mockedGet).toHaveBeenCalledWith({
      endpoint: '/api/v1/semantic_layer/',
    });
  });

  await selectOption('Semantic layer', 'Snowflake SL');

  await waitFor(() => {
    expect(mockedPost).toHaveBeenCalledWith({
      endpoint: '/api/v1/semantic_layer/layer-1/schema/runtime',
      jsonPayload: {},
    });
  });

  await waitFor(() => {
    expect(mockedPost).toHaveBeenCalledWith({
      endpoint: '/api/v1/semantic_layer/layer-1/views',
      jsonPayload: { runtime_data: {} },
    });
  });

  await selectOption('Semantic views', 'orders');
  await userEvent.click(
    screen.getByRole('button', { name: /add 1 view\(s\)/i }),
  );

  await waitFor(() => {
    expect(mockedPost).toHaveBeenCalledWith({
      endpoint: '/api/v1/semantic_view/',
      jsonPayload: {
        views: [
          {
            name: 'orders',
            semantic_layer_uuid: 'layer-1',
            configuration: {},
          },
        ],
      },
    });
  });

  expect(props.addSuccessToast).toHaveBeenCalledWith(
    '1 semantic view(s) added',
  );
  expect(props.onSuccess).toHaveBeenCalled();
  expect(props.onHide).toHaveBeenCalled();
});

test('labels a view whose archived twin holds its slot', async () => {
  mockedGet.mockResolvedValue({
    json: { result: [{ uuid: 'layer-1', name: 'Snowflake SL' }] },
  });
  mockedPost.mockImplementation(({ endpoint }: { endpoint: string }) => {
    if (endpoint === '/api/v1/semantic_layer/layer-1/schema/runtime') {
      return Promise.resolve({ json: { result: { properties: {} } } });
    }
    if (endpoint === '/api/v1/semantic_layer/layer-1/views') {
      return Promise.resolve({
        json: {
          result: [
            { name: 'orders', already_added: true, archived: true },
            { name: 'customers', already_added: true },
          ],
        },
      });
    }
    return Promise.reject(new Error(`Unexpected endpoint: ${endpoint}`));
  });

  render(<AddSemanticViewModal {...createProps()} />);

  await selectOption('Semantic layer', 'Snowflake SL');
  await waitFor(() => {
    expect(
      screen.getByRole('combobox', { name: 'Semantic views' }),
    ).toBeEnabled();
  });
  await userEvent.click(
    screen.getByRole('combobox', { name: 'Semantic views' }),
  );
  expect(
    await screen.findByRole('option', { name: 'orders (archived)' }),
  ).toHaveAttribute('aria-disabled', 'true');
  expect(
    screen.getByRole('option', { name: 'customers (already added)' }),
  ).toBeInTheDocument();
});

test('shows partial success feedback when only some semantic views are created', async () => {
  mockedGet.mockResolvedValue({
    json: {
      result: [{ uuid: 'layer-1', name: 'Snowflake SL' }],
    },
  });

  mockedPost.mockImplementation(({ endpoint }: { endpoint: string }) => {
    if (endpoint === '/api/v1/semantic_layer/layer-1/schema/runtime') {
      return Promise.resolve({ json: { result: { properties: {} } } });
    }
    if (endpoint === '/api/v1/semantic_layer/layer-1/views') {
      return Promise.resolve({
        json: {
          result: [
            { name: 'orders', already_added: false },
            { name: 'customers', already_added: false },
          ],
        },
      });
    }
    if (endpoint === '/api/v1/semantic_view/') {
      return Promise.resolve({
        json: {
          result: {
            created: [{ uuid: 'view-1', name: 'orders' }],
            errors: [{ name: 'customers', error: 'create failed' }],
          },
        },
      });
    }
    return Promise.reject(new Error(`Unexpected endpoint: ${endpoint}`));
  });

  const props = createProps();
  render(<AddSemanticViewModal {...props} />);

  await selectOption('Semantic layer', 'Snowflake SL');
  await waitFor(() => {
    expect(
      screen.getByRole('combobox', { name: 'Semantic views' }),
    ).toBeInTheDocument();
  });

  await selectOption('Semantic views', 'orders');
  await selectOption('Semantic views', 'customers');
  await userEvent.click(
    screen.getByRole('button', { name: /add 2 view\(s\)/i }),
  );

  await waitFor(() => {
    expect(props.addSuccessToast).toHaveBeenCalledWith(
      '1 semantic view(s) added',
    );
    expect(props.addDangerToast).toHaveBeenCalledWith(
      '1 semantic view(s) failed to add: customers',
    );
  });
  expect(screen.getByRole('alert')).toHaveTextContent(
    'customers: create failed',
  );
  expect(
    screen.getByRole('button', { name: /add 1 view\(s\)/i }),
  ).toBeEnabled();
  await selectOption('Semantic views', 'orders (already added)');
  expect(
    screen.getByRole('button', { name: /add 1 view\(s\)/i }),
  ).toBeEnabled();
  expect(props.onSuccess).toHaveBeenCalledTimes(1);
  expect(props.onHide).not.toHaveBeenCalled();
  mockedPost.mockResolvedValueOnce({
    json: { result: { created: [{ uuid: 'view-2', name: 'customers' }] } },
  });
  await userEvent.click(
    screen.getByRole('button', { name: /add 1 view\(s\)/i }),
  );
  expect(mockedPost).toHaveBeenLastCalledWith({
    endpoint: '/api/v1/semantic_view/',
    jsonPayload: {
      views: [
        {
          name: 'customers',
          semantic_layer_uuid: 'layer-1',
          configuration: {},
        },
      ],
    },
  });
  await waitFor(() => expect(props.onHide).toHaveBeenCalledTimes(1));
});

test.each([
  [
    'all failed',
    {
      result: {
        created: [],
        errors: [
          { name: 'orders', error: 'Invalid <script>model</script>' },
          { name: 'customers', error: { configuration: ['Missing field'] } },
        ],
      },
    },
    [
      'Failed to add orders: Invalid <script>model</script>',
      'Failed to add customers: configuration: Missing field',
    ],
  ],
  [
    'malformed',
    { result: { errors: 'private provider details' } },
    ['An error occurred while adding semantic views'],
  ],
  [
    'malformed success',
    { result: { created: [null], errors: [null] } },
    ['An error occurred while adding semantic views'],
  ],
])(
  'shows safe inline creation feedback for %s',
  async (_label, body, messages) => {
    mockedGet.mockResolvedValue({
      json: { result: [{ uuid: 'layer-1', name: 'Test layer' }] },
    });
    mockedPost.mockImplementation(({ endpoint }: { endpoint: string }) => {
      if (endpoint.endsWith('/schema/runtime'))
        return Promise.resolve({ json: { result: { properties: {} } } });
      if (endpoint.endsWith('/views'))
        return Promise.resolve({
          json: {
            result: [
              { name: 'orders', already_added: false },
              { name: 'customers', already_added: false },
            ],
          },
        });
      return _label === 'malformed success'
        ? Promise.resolve({ json: body })
        : Promise.reject({ status: 422, json: async () => body });
    });
    const props = createProps();
    render(<AddSemanticViewModal {...props} />);
    await selectOption('Semantic layer', 'Test layer');
    await selectOption('Semantic views', 'orders');
    await selectOption('Semantic views', 'customers');
    await userEvent.click(
      screen.getByRole('button', { name: /add 2 view\(s\)/i }),
    );
    const alert = await screen.findByRole('alert');
    messages.forEach(message => expect(alert).toHaveTextContent(message));
    expect(alert.querySelector('script')).toBeNull();
    expect(alert).not.toHaveTextContent('private provider details');
    if (_label.startsWith('malformed')) {
      expect(props.addDangerToast).toHaveBeenCalledWith(
        'An error occurred while adding semantic views',
      );
    }
    expect(props.onHide).not.toHaveBeenCalled();
    expect(props.onSuccess).not.toHaveBeenCalled();
    expect(
      screen.getByRole('button', { name: /add 2 view\(s\)/i }),
    ).toBeEnabled();
  },
);

test('a creation response cannot update a closed and reopened modal', async () => {
  let finishSave: (value: unknown) => void = () => {};
  const pendingSave = new Promise(resolve => {
    finishSave = resolve;
  });
  mockedGet.mockResolvedValue({
    json: { result: [{ uuid: 'layer-1', name: 'Test layer' }] },
  });
  mockedPost.mockImplementation(({ endpoint }: { endpoint: string }) => {
    if (endpoint.endsWith('/schema/runtime'))
      return Promise.resolve({ json: { result: { properties: {} } } });
    if (endpoint.endsWith('/views'))
      return Promise.resolve({
        json: { result: [{ name: 'orders', already_added: false }] },
      });
    return pendingSave;
  });
  const props = createProps();
  const { rerender } = render(<AddSemanticViewModal {...props} />);
  await selectOption('Semantic layer', 'Test layer');
  await selectOption('Semantic views', 'orders');
  await userEvent.click(
    screen.getByRole('button', { name: /add 1 view\(s\)/i }),
  );
  rerender(<AddSemanticViewModal {...props} show={false} />);
  rerender(<AddSemanticViewModal {...props} />);
  await act(async () => {
    finishSave({
      json: { result: { created: [{ uuid: 'view-1', name: 'orders' }] } },
    });
  });
  expect(props.onSuccess).toHaveBeenCalledTimes(1);
  expect(props.onHide).not.toHaveBeenCalled();
  expect(props.addSuccessToast).toHaveBeenCalledWith(
    '1 semantic view(s) added',
  );
  expect(screen.queryByRole('alert')).not.toBeInTheDocument();
});

test.each([1, 2, 100])(
  'counts %s unnamed failures without a long toast',
  async count => {
    mockedGet.mockResolvedValue({
      json: { result: [{ uuid: 'layer-1', name: 'Test layer' }] },
    });
    mockedPost.mockImplementation(({ endpoint }: { endpoint: string }) => {
      if (endpoint.endsWith('/schema/runtime'))
        return Promise.resolve({ json: { result: { properties: {} } } });
      if (endpoint.endsWith('/views'))
        return Promise.resolve({
          json: { result: [{ name: 'orders', already_added: false }] },
        });
      return Promise.resolve({
        json: {
          result: {
            created: [],
            errors: Array.from({ length: count }, (_, index) => ({
              name: count === 2 && index === 0 ? 'orders' : null,
              error: 'Invalid view',
            })),
          },
        },
      });
    });
    const props = createProps();
    render(<AddSemanticViewModal {...props} />);
    await selectOption('Semantic layer', 'Test layer');
    await selectOption('Semantic views', 'orders');
    await userEvent.click(
      screen.getByRole('button', { name: /add 1 view\(s\)/i }),
    );
    await waitFor(() =>
      expect(props.addDangerToast).toHaveBeenCalledWith(
        count === 2
          ? '2 semantic view(s) failed to add: orders'
          : `${count} semantic view(s) failed to add`,
      ),
    );
  },
);

test('clears failures on a configuration change and bounds a large failure list', async () => {
  mockedGet.mockResolvedValue({
    json: { result: [{ uuid: 'layer-1', name: 'Test layer' }] },
  });
  mockedPost.mockImplementation(({ endpoint }: { endpoint: string }) => {
    if (endpoint.endsWith('/schema/runtime'))
      return Promise.resolve({
        json: {
          result: { properties: { note: { type: 'string', title: 'Note' } } },
        },
      });
    if (endpoint.endsWith('/views'))
      return Promise.resolve({
        json: { result: [{ name: 'orders', already_added: false }] },
      });
    return Promise.resolve({
      json: {
        result: {
          created: [],
          errors: Array.from({ length: 100 }, (_, index) => ({
            name: `view-${index}`,
            error: 'Invalid view',
          })),
        },
      },
    });
  });
  const props = createProps();
  render(<AddSemanticViewModal {...props} />);
  await selectOption('Semantic layer', 'Test layer');
  fireEvent.change(await screen.findByRole('textbox', { name: 'Note' }), {
    target: { value: 'schema' },
  });
  await waitFor(() =>
    expect(
      screen.getByRole('combobox', { name: 'Semantic views' }),
    ).toBeEnabled(),
  );
  await selectOption('Semantic views', 'orders');
  await userEvent.click(
    screen.getByRole('button', { name: /add 1 view\(s\)/i }),
  );
  const alert = await screen.findByRole('alert');
  expect(alert).toHaveTextContent('view-99');
  expect(props.addDangerToast).toHaveBeenCalledWith(
    '100 semantic view(s) failed to add',
  );
  const region = screen.getByRole('region', {
    name: 'Some semantic views could not be added',
  });
  expect(region).toHaveStyleRule('overflow-y', 'auto');
  expect(region).toHaveStyleRule('max-height', '240px');
  fireEvent.change(screen.getByRole('textbox', { name: 'Note' }), {
    target: { value: 'another schema' },
  });
  await waitFor(() =>
    expect(screen.queryByRole('alert')).not.toBeInTheDocument(),
  );
});

test('shows toast when loading semantic layers fails', async () => {
  mockedGet.mockRejectedValue(new Error('boom'));
  const props = createProps();

  render(<AddSemanticViewModal {...props} />);

  await waitFor(() => {
    expect(props.addDangerToast).toHaveBeenCalledWith(
      'An error occurred while fetching semantic layers',
    );
  });
});

test('shows toast when add semantic views fails', async () => {
  mockedGet.mockResolvedValue({
    json: {
      result: [{ uuid: 'layer-1', name: 'Snowflake SL' }],
    },
  });

  mockedPost.mockImplementation(({ endpoint }: { endpoint: string }) => {
    if (endpoint === '/api/v1/semantic_layer/layer-1/schema/runtime') {
      return Promise.resolve({ json: { result: { properties: {} } } });
    }
    if (endpoint === '/api/v1/semantic_layer/layer-1/views') {
      return Promise.resolve({
        json: {
          result: [{ name: 'orders', already_added: false }],
        },
      });
    }
    if (endpoint === '/api/v1/semantic_view/') {
      return Promise.reject(new Error('save failed'));
    }
    return Promise.reject(new Error(`Unexpected endpoint: ${endpoint}`));
  });

  const props = createProps();
  render(<AddSemanticViewModal {...props} />);

  await selectOption('Semantic layer', 'Snowflake SL');
  await waitFor(() => {
    expect(
      screen.getByRole('combobox', { name: 'Semantic views' }),
    ).toBeInTheDocument();
  });

  await selectOption('Semantic views', 'orders');
  await userEvent.click(
    screen.getByRole('button', { name: /add 1 view\(s\)/i }),
  );

  await waitFor(() => {
    expect(props.addDangerToast).toHaveBeenCalledWith(
      'An error occurred while adding semantic views',
    );
  });
  expect(screen.getByRole('alert')).toHaveTextContent(
    'An error occurred while adding semantic views',
  );
  expect(screen.getByRole('alert')).not.toHaveTextContent('save failed');
  expect(props.onHide).not.toHaveBeenCalled();
});

test.each([
  [
    'the default cap',
    {
      message:
        'Too many views in one request: 101 provided, at most 100 allowed.',
    },
    'Too many views in one request: 101 provided, at most 100 allowed.',
  ],
  [
    'a non-default cap',
    {
      message:
        'Too many views in one request: 26 provided, at most 25 allowed.',
    },
    'Too many views in one request: 26 provided, at most 25 allowed.',
  ],
  [
    'a refusal without a message',
    { message: { detail: 'private provider details' } },
    'An error occurred while adding semantic views',
  ],
  [
    'a refusal that is not an object',
    'private provider details',
    'An error occurred while adding semantic views',
  ],
])(
  'a batch refused before any lookup explains %s and keeps the selection',
  async (_label, body, expected) => {
    mockedGet.mockResolvedValue({
      json: { result: [{ uuid: 'layer-1', name: 'Test layer' }] },
    });
    mockedPost.mockImplementation(({ endpoint }: { endpoint: string }) => {
      if (endpoint.endsWith('/schema/runtime'))
        return Promise.resolve({ json: { result: { properties: {} } } });
      if (endpoint.endsWith('/views'))
        return Promise.resolve({
          json: {
            result: [
              { name: 'orders', already_added: false },
              { name: 'customers', already_added: false },
            ],
          },
        });
      return Promise.reject({ status: 400, json: async () => body });
    });
    const props = createProps();
    render(<AddSemanticViewModal {...props} />);
    await selectOption('Semantic layer', 'Test layer');
    await selectOption('Semantic views', 'orders');
    await selectOption('Semantic views', 'customers');
    await userEvent.click(
      screen.getByRole('button', { name: /add 2 view\(s\)/i }),
    );
    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent(expected);
    expect(alert).not.toHaveTextContent('private provider details');
    expect(props.addDangerToast).toHaveBeenCalledTimes(1);
    expect(props.addDangerToast).toHaveBeenCalledWith(expected);
    expect(props.addSuccessToast).not.toHaveBeenCalled();
    expect(props.onSuccess).not.toHaveBeenCalled();
    expect(props.onHide).not.toHaveBeenCalled();
    // The refused batch stays selected so the user can trim it and retry.
    expect(
      screen.getByRole('button', { name: /add 2 view\(s\)/i }),
    ).toBeEnabled();
  },
);

test('a batch refusal cannot update a closed and reopened modal', async () => {
  let refuseSave: (reason: unknown) => void = () => {};
  const pendingSave = new Promise((_resolve, reject) => {
    refuseSave = reject;
  });
  mockedGet.mockResolvedValue({
    json: { result: [{ uuid: 'layer-1', name: 'Test layer' }] },
  });
  mockedPost.mockImplementation(({ endpoint }: { endpoint: string }) => {
    if (endpoint.endsWith('/schema/runtime'))
      return Promise.resolve({ json: { result: { properties: {} } } });
    if (endpoint.endsWith('/views'))
      return Promise.resolve({
        json: { result: [{ name: 'orders', already_added: false }] },
      });
    return pendingSave;
  });
  const props = createProps();
  const { rerender } = render(<AddSemanticViewModal {...props} />);
  await selectOption('Semantic layer', 'Test layer');
  await selectOption('Semantic views', 'orders');
  await userEvent.click(
    screen.getByRole('button', { name: /add 1 view\(s\)/i }),
  );
  rerender(<AddSemanticViewModal {...props} show={false} />);
  rerender(<AddSemanticViewModal {...props} />);
  await act(async () => {
    refuseSave({
      status: 400,
      json: async () => ({
        message:
          'Too many views in one request: 2 provided, at most 1 allowed.',
      }),
    });
  });
  expect(props.addDangerToast).not.toHaveBeenCalled();
  expect(screen.queryByRole('alert')).not.toBeInTheDocument();
});

// ---------------------------------------------------------------------------
// Large-catalog / refresh-stability regression tests
// ---------------------------------------------------------------------------

/**
 * Runtime schema whose metrics field is a dependency of a dynamic field, so
 * every metrics selection triggers the debounced schema-refresh cycle — the
 * shape that made per-selection refreshes remount the form pre-fix.
 */
const dynamicMetricsSchema = {
  properties: {
    metrics: {
      type: 'array',
      items: { enum: ['m1', 'm2', 'm3'] },
    },
    dimensions: {
      type: 'array',
      items: { enum: ['d1', 'd2'] },
      'x-dynamic': true,
      'x-dependsOn': ['metrics'],
    },
  },
};

/**
 * Same metrics picker without the dynamic dependency: selections trigger no
 * schema-refresh cycle, so tests that only care about form-state wiring wait
 * on a single debounce instead of one per pick.
 */
const staticMetricsSchema = {
  properties: {
    metrics: {
      type: 'array',
      items: { enum: ['m1', 'm2', 'm3'] },
    },
  },
};

const pickFromSelect = async (name: RegExp, optionTitle: string) => {
  const box = await screen.findByRole('combobox', { name });
  await userEvent.click(box);
  const option = await waitFor(() => {
    const el = Array.from(
      document.querySelectorAll('.ant-select-item-option'),
    ).find(e => e.getAttribute('title') === optionTitle);
    if (!el) throw new Error(`option ${optionTitle} not rendered yet`);
    return el as HTMLElement;
  });
  await userEvent.click(option);
};

const selectedTag = (title: string) =>
  document.querySelector(`.ant-select-selection-item[title="${title}"]`);

const mockLayerWithSchema = (
  schema: Record<string, unknown>,
  overrides: Record<string, (payload?: unknown) => Promise<unknown>> = {},
) => {
  mockedGet.mockResolvedValue({
    json: { result: [{ uuid: 'layer-1', name: 'Snowflake SL' }] },
  });
  mockedPost.mockImplementation(
    ({ endpoint, jsonPayload }: { endpoint: string; jsonPayload: unknown }) => {
      if (overrides[endpoint]) return overrides[endpoint](jsonPayload);
      if (endpoint === '/api/v1/semantic_layer/layer-1/schema/runtime') {
        return Promise.resolve({ json: { result: schema } });
      }
      if (endpoint === '/api/v1/semantic_layer/layer-1/views') {
        return Promise.resolve({
          json: { result: [{ name: 'orders', already_added: false }] },
        });
      }
      if (endpoint === '/api/v1/semantic_view/') {
        return Promise.resolve({
          json: { result: { created: [{ uuid: 'view-1', name: 'orders' }] } },
        });
      }
      return Promise.reject(new Error(`Unexpected endpoint: ${endpoint}`));
    },
  );
};

test('metric selections survive identical schema refreshes without losing state', async () => {
  mockLayerWithSchema(dynamicMetricsSchema);
  render(<AddSemanticViewModal {...createProps()} />);
  await selectOption('Semantic layer', 'Snowflake SL');

  await pickFromSelect(/metrics/i, 'm1');
  // The debounced refresh fires and returns a payload identical to the
  // current schema; the form must not remount and the selection must hold.
  await waitFor(
    () => {
      const refreshCalls = mockedPost.mock.calls.filter(
        ([{ endpoint, jsonPayload }]) =>
          endpoint === '/api/v1/semantic_layer/layer-1/schema/runtime' &&
          (jsonPayload as { runtime_data?: unknown })?.runtime_data,
      );
      expect(refreshCalls.length).toBeGreaterThanOrEqual(1);
    },
    { timeout: 10000 },
  );
  expect(selectedTag('m1')).toBeTruthy();

  await pickFromSelect(/metrics/i, 'm2');
  await waitFor(
    () => {
      expect(selectedTag('m2')).toBeTruthy();
    },
    { timeout: 10000 },
  );
  // Both selections intact after two refresh cycles.
  expect(selectedTag('m1')).toBeTruthy();
});

test('a const array default does not loop updates', async () => {
  mockLayerWithSchema({
    properties: {
      marker: { const: [] },
      metrics: { type: 'array', items: { enum: ['m1', 'm2'] } },
    },
  });
  const consoleError = jest.spyOn(console, 'error').mockImplementation();
  try {
    render(<AddSemanticViewModal {...createProps()} />);
    await selectOption('Semantic layer', 'Snowflake SL');

    // Pre-fix, ConstControl's reference comparison re-fired handleChange on
    // every cycle for an array const → "Maximum update depth exceeded".
    expect(
      await screen.findByRole('combobox', { name: /metrics/i }),
    ).toBeInTheDocument();
    expect(
      consoleError.mock.calls.find(args =>
        String(args[0]).includes('Maximum update depth'),
      ),
    ).toBeUndefined();
  } finally {
    consoleError.mockRestore();
  }
});

test('a failed array-only refresh keeps views and Add usable with a bounded retry', async () => {
  const schemaWithMode = {
    ...dynamicMetricsSchema,
    properties: {
      ...dynamicMetricsSchema.properties,
      mode: {
        type: 'string',
        title: 'Mode',
        enum: ['full', 'cube'],
        'x-dynamic': true,
        'x-dependsOn': ['mode'],
      },
    },
  };
  mockLayerWithSchema(schemaWithMode, {
    '/api/v1/semantic_layer/layer-1/schema/runtime': (payload: unknown) => {
      if ((payload as { runtime_data?: unknown })?.runtime_data) {
        return Promise.reject(new Error('refresh boom'));
      }
      return Promise.resolve({ json: { result: schemaWithMode } });
    },
  });
  const props = createProps();
  render(<AddSemanticViewModal {...props} />);
  await selectOption('Semantic layer', 'Snowflake SL');

  await pickFromSelect(/metrics/i, 'm1');
  await waitFor(
    () => {
      expect(props.addDangerToast).toHaveBeenCalledWith(
        'An error occurred while refreshing the runtime schema',
      );
    },
    { timeout: 10000 },
  );
  await waitFor(
    () =>
      expect(mockedPost).toHaveBeenCalledWith({
        endpoint: '/api/v1/semantic_layer/layer-1/schema/runtime',
        jsonPayload: {
          runtime_data: expect.objectContaining({
            metrics: expect.arrayContaining(['m1']),
          }),
        },
      }),
    { timeout: 10000 },
  );
  // The user's selection is untouched by the failure (spec FR-005).
  expect(selectedTag('m1')).toBeTruthy();
  await waitFor(
    () => {
      expect(
        screen.getByRole('combobox', { name: 'Semantic views' }),
      ).toBeEnabled();
    },
    { timeout: 10000 },
  );
  await selectOption('Semantic views', 'orders');
  expect(screen.getByRole('button', { name: /Add 1 view/ })).toBeEnabled();
  await pickFromSelect(/metrics/i, 'm2');
  await waitFor(
    () =>
      expect(mockedPost).toHaveBeenCalledWith({
        endpoint: '/api/v1/semantic_layer/layer-1/schema/runtime',
        jsonPayload: {
          runtime_data: expect.objectContaining({
            metrics: expect.arrayContaining(['m2']),
          }),
        },
      }),
    { timeout: 10000 },
  );
});

test('the save payload carries every selected metric', async () => {
  // Static schema on purpose: this test pins the form-state -> payload
  // wiring, not the refresh cycle (covered by the refresh tests above), so
  // it waits on one views-fetch debounce rather than one per pick.
  mockLayerWithSchema(staticMetricsSchema);
  render(<AddSemanticViewModal {...createProps()} />);
  await selectOption('Semantic layer', 'Snowflake SL');

  await pickFromSelect(/metrics/i, 'm1');
  await pickFromSelect(/metrics/i, 'm2');
  await pickFromSelect(/metrics/i, 'm3');

  await waitFor(
    () => {
      expect(mockedPost).toHaveBeenCalledWith({
        endpoint: '/api/v1/semantic_layer/layer-1/views',
        jsonPayload: { runtime_data: { metrics: ['m1', 'm2', 'm3'] } },
      });
      expect(
        screen.getByRole('combobox', { name: 'Semantic views' }),
      ).toBeEnabled();
    },
    { timeout: 10000 },
  );
  // Each metric pick schedules a debounced views refetch, and fetchViews()
  // clears the current view selection before its response arrives. Waiting only
  // for the combobox to enable leaves a later refetch in flight, which would
  // drop the pick below and leave handleSave with nothing to create. Wait until
  // the refetches have stopped before selecting.
  const viewsFetchCount = () =>
    mockedPost.mock.calls.filter(
      ([{ endpoint }]) => endpoint === '/api/v1/semantic_layer/layer-1/views',
    ).length;
  let previousViewsFetches = -1;
  await waitFor(
    () => {
      const current = viewsFetchCount();
      const settled = current > 0 && current === previousViewsFetches;
      previousViewsFetches = current;
      if (!settled) {
        throw new Error('views refetch still in flight');
      }
    },
    { timeout: 15000, interval: 700 },
  );

  await pickFromSelect(/semantic views/i, 'orders');
  await userEvent.click(
    screen.getByRole('button', { name: /add 1 view\(s\)/i }),
  );

  // Every selected metric reaches the persistence payload untruncated
  // (spec FR-004; the 500-value propagation itself is pinned at the
  // control level in MultiEnumControl.test.tsx).
  await waitFor(() => {
    expect(mockedPost).toHaveBeenCalledWith({
      endpoint: '/api/v1/semantic_view/',
      jsonPayload: {
        views: [
          {
            name: 'orders',
            semantic_layer_uuid: 'layer-1',
            configuration: expect.objectContaining({
              metrics: ['m1', 'm2', 'm3'],
            }),
          },
        ],
      },
    });
  });
});

test('renders and selects within a 500-metric runtime schema', async () => {
  const consoleErrorSpy = jest.spyOn(console, 'error').mockImplementation();
  let resolveSelectedRefresh: (() => void) | undefined;
  mockLayerWithSchema(largeRuntimeSchema as Record<string, unknown>, {
    '/api/v1/semantic_layer/layer-1/schema/runtime': (payload: unknown) => {
      const data = (payload as { runtime_data?: { metrics?: string[] } })
        ?.runtime_data;
      if (data?.metrics?.includes(largeMetricEnum[42])) {
        return new Promise(resolve => {
          resolveSelectedRefresh = () =>
            resolve({ json: { result: largeRuntimeSchema } });
        });
      }
      return Promise.resolve({ json: { result: largeRuntimeSchema } });
    },
  });
  render(<AddSemanticViewModal {...createProps()} />);
  await selectOption('Semantic layer', 'Snowflake SL');

  const metricsBox = await screen.findByRole('combobox', { name: /metrics/i });
  await userEvent.click(metricsBox);
  await userEvent.type(metricsBox, largeMetricEnum[42]);
  const option = await waitFor(() => {
    const el = Array.from(
      document.querySelectorAll('.ant-select-item-option'),
    ).find(e => e.getAttribute('title') === largeMetricEnum[42]);
    if (!el) throw new Error('option not rendered yet');
    return el as HTMLElement;
  });
  await userEvent.click(option);
  expect(selectedTag(largeMetricEnum[42])).toBeTruthy();

  // Finish this metric's own refresh before unmounting; an earlier refresh
  // for empty runtime data does not prove the selected metric was applied.
  await waitFor(() => {
    expect(mockedPost).toHaveBeenCalledWith({
      endpoint: '/api/v1/semantic_layer/layer-1/schema/runtime',
      jsonPayload: {
        runtime_data: expect.objectContaining({
          metrics: [largeMetricEnum[42]],
        }),
      },
    });
    expect(resolveSelectedRefresh).toBeDefined();
  });
  await act(async () => {
    resolveSelectedRefresh?.();
  });
  expect(selectedTag(largeMetricEnum[42])).toBeTruthy();
  expect(
    consoleErrorSpy.mock.calls.find(args =>
      String(args[0]).includes('Maximum update depth'),
    ),
  ).toBeUndefined();
});

const databaseSchema = (schemas: string[]) => ({
  type: 'object',
  required: ['database', 'schema'],
  properties: {
    database: {
      type: 'string',
      title: 'Database',
      enum: ['first', 'second', 'third'],
      'x-enumNames': ['first', 'second', 'third'],
    },
    schema: {
      type: 'string',
      title: 'Schema',
      enum: schemas,
      'x-dynamic': true,
      'x-dependsOn': ['database'],
    },
    note: { type: 'string', title: 'Note' },
  },
});

type PendingSchema = {
  resolve: (schema: Record<string, unknown> | null) => void;
  reject: (error: unknown) => void;
};

async function chooseDependentOption(name: string, value: string) {
  fireEvent.mouseDown(await screen.findByRole('combobox', { name }));
  const option = await waitFor(() => {
    const item = document.querySelector(
      `.ant-select-item-option[title="${value}"]`,
    );
    if (!item) throw new Error(`Missing option ${value}`);
    return item;
  });
  fireEvent.click(option);
  // JSON Forms emits onChange after its own 10 ms debounce; the modal's
  // 500 ms schema-fetch debounce must not have elapsed at this point.
  await act(async () => {
    jest.advanceTimersByTime(10);
  });
}

async function openDependentSchemaForm(
  makeSchema: typeof databaseSchema = databaseSchema,
  { strict = false }: { strict?: boolean } = {},
) {
  jest.useFakeTimers();
  const pending: PendingSchema[] = [];
  const initial = makeSchema(['shared', 'old_only']);
  mockLayerWithSchema(initial, {
    '/api/v1/semantic_layer/layer-1/schema/runtime': (payload: unknown) => {
      if (!(payload as { runtime_data?: unknown })?.runtime_data) {
        return Promise.resolve({ json: { result: initial } });
      }
      return new Promise((resolve, reject) => {
        pending.push({
          resolve: schema => resolve({ json: { result: schema } }),
          reject,
        });
      });
    },
  });
  const props = createProps();
  const modal = <AddSemanticViewModal {...props} />;
  const { rerender, unmount } = render(
    strict ? <StrictMode>{modal}</StrictMode> : modal,
  );
  await chooseDependentOption('Semantic layer', 'Snowflake SL');
  // Let JSON Forms emit its mount-time change before selecting a database.
  // Otherwise that delayed event can reset the dependency snapshot mid-pick.
  await act(async () => {
    jest.advanceTimersByTime(10);
  });
  await chooseDependentOption('Database', 'first');
  await act(async () => {
    jest.advanceTimersByTime(SCHEMA_REFRESH_DEBOUNCE_MS);
  });
  expect(pending).toHaveLength(1);
  await act(async () => {
    pending[0].resolve(initial);
  });
  return { pending, props, rerender, unmount };
}

const viewsRequests = () =>
  mockedPost.mock.calls
    .map(([request]) => request)
    .filter(
      ({ endpoint }: { endpoint: string }) =>
        endpoint === '/api/v1/semantic_layer/layer-1/views',
    );

test.each(['shared', 'old_only'])(
  'dependent options are unavailable through debounce/loading and validate selection %s',
  async selection => {
    const { pending } = await openDependentSchemaForm();
    await chooseDependentOption('Schema', selection);
    await chooseDependentOption('Database', 'second');
    const schema = screen.getByRole('combobox', { name: 'Schema' });
    expect(schema).toBeDisabled();
    expect(pending).toHaveLength(1);
    await act(async () => {
      jest.advanceTimersByTime(SCHEMA_REFRESH_DEBOUNCE_MS - 1);
    });
    expect(schema).toBeDisabled();
    expect(pending).toHaveLength(1);
    await act(async () => {
      jest.advanceTimersByTime(1);
    });
    expect(pending).toHaveLength(2);
    expect(schema).toBeDisabled();
    await act(async () => {
      pending[1].resolve(databaseSchema(['shared', 'new_only']));
    });
    await waitFor(() => expect(schema).toBeEnabled());
    if (selection === 'shared') {
      expect(schema.closest('.ant-select')).toHaveTextContent('shared');
    } else {
      expect(selectedTag('old_only')).toBeNull();
    }
    fireEvent.mouseDown(schema);
    expect(await screen.findByText('new_only')).toBeInTheDocument();
    expect(
      document.querySelector('.ant-select-item-option[title="old_only"]'),
    ).toBeNull();
  },
);

test('a debounced refresh scheduled before unmount never fires', async () => {
  const { pending, unmount } = await openDependentSchemaForm();
  const viewsBefore = viewsRequests().length;
  await chooseDependentOption('Database', 'second');
  unmount();
  await act(async () => {
    jest.advanceTimersByTime(SCHEMA_REFRESH_DEBOUNCE_MS * 2);
  });
  // A timer that outlives the modal posts on behalf of a component that is
  // gone, and in this file it would land in the next test's mocks.
  expect(pending).toHaveLength(1);
  expect(viewsRequests()).toHaveLength(viewsBefore);
});

test('StrictMode remounting keeps dependency refreshes and views fetches working', async () => {
  // StrictMode mounts, runs the unmount cleanup, then mounts again in
  // development. The opening helper already requires the Database change to
  // post a schema refresh, which a stale unmounted flag would swallow.
  const { pending } = await openDependentSchemaForm(databaseSchema, {
    strict: true,
  });
  expect(pending).toHaveLength(1);
  const viewsBefore = viewsRequests().length;
  await chooseDependentOption('Schema', 'shared');
  await act(async () => {
    jest.advanceTimersByTime(SCHEMA_REFRESH_DEBOUNCE_MS);
  });
  expect(viewsRequests().length).toBeGreaterThan(viewsBefore);
});

test('a views fetch scheduled before unmount never fires', async () => {
  const { pending, unmount } = await openDependentSchemaForm();
  const viewsBefore = viewsRequests().length;
  // A complete form queues a views fetch behind the modal's debounce.
  await chooseDependentOption('Schema', 'shared');
  unmount();
  await act(async () => {
    jest.advanceTimersByTime(SCHEMA_REFRESH_DEBOUNCE_MS * 2);
  });
  expect(pending).toHaveLength(1);
  expect(viewsRequests()).toHaveLength(viewsBefore);
});

test('a runtime schema response delivered after unmount fetches no views', async () => {
  let finishSchema: (() => void) | undefined;
  mockLayerWithSchema(
    {},
    {
      '/api/v1/semantic_layer/layer-1/schema/runtime': () =>
        new Promise(resolve => {
          finishSchema = () => resolve({ json: { result: {} } });
        }),
    },
  );
  const props = createProps();
  const { unmount } = render(<AddSemanticViewModal {...props} />);
  await selectOption('Semantic layer', 'Snowflake SL');
  await waitFor(() => expect(finishSchema).toBeDefined());
  unmount();
  // A schema with no properties would otherwise fetch views right away.
  await act(async () => {
    finishSchema?.();
  });
  expect(viewsRequests()).toHaveLength(0);
  expect(props.addDangerToast).not.toHaveBeenCalled();
});

test('a form change delivered after unmount schedules no refresh', async () => {
  const { pending, unmount } = await openDependentSchemaForm();
  const viewsBefore = viewsRequests().length;
  fireEvent.mouseDown(screen.getByRole('combobox', { name: 'Database' }));
  const option = await waitFor(() => {
    const item = document.querySelector(
      '.ant-select-item-option[title="second"]',
    );
    if (!item) throw new Error('Missing option second');
    return item;
  });
  fireEvent.click(option);
  // Unmount inside JSON Forms' own 10 ms change debounce, so its onChange
  // reaches the modal only after the modal is gone.
  unmount();
  await act(async () => {
    jest.advanceTimersByTime(SCHEMA_REFRESH_DEBOUNCE_MS * 2);
  });
  expect(pending).toHaveLength(1);
  expect(viewsRequests()).toHaveLength(viewsBefore);
});

test('dependent options ignore an older response while the latest refresh is pending', async () => {
  const { pending } = await openDependentSchemaForm();
  await chooseDependentOption('Schema', 'shared');
  await chooseDependentOption('Database', 'second');
  await act(async () => {
    jest.advanceTimersByTime(SCHEMA_REFRESH_DEBOUNCE_MS);
  });
  await chooseDependentOption('Database', 'third');
  const schema = screen.getByRole('combobox', { name: 'Schema' });
  await act(async () => {
    pending[1].resolve(databaseSchema(['wrong_database']));
  });
  expect(schema).toBeDisabled();
  expect(schema.closest('.ant-select')).toHaveTextContent('shared');
  await act(async () => {
    jest.advanceTimersByTime(SCHEMA_REFRESH_DEBOUNCE_MS);
  });
  expect(pending).toHaveLength(3);
  await act(async () => {
    pending[2].resolve(databaseSchema(['shared', 'third_only']));
  });
  await waitFor(() => expect(schema).toBeEnabled());
  fireEvent.mouseDown(schema);
  expect(await screen.findByText('third_only')).toBeInTheDocument();
  expect(screen.queryByText('wrong_database')).not.toBeInTheDocument();
  expect(schema.closest('.ant-select')).toHaveTextContent('shared');
});

test('dependent options stay unavailable after an error and recover on the bounded retry', async () => {
  const { pending, props } = await openDependentSchemaForm();
  await chooseDependentOption('Schema', 'shared');
  await chooseDependentOption('Database', 'second');
  await act(async () => {
    jest.advanceTimersByTime(SCHEMA_REFRESH_DEBOUNCE_MS);
  });
  await act(async () => {
    pending[1].reject(new Error('offline'));
  });
  expect(props.addDangerToast).toHaveBeenCalledWith(
    'An error occurred while refreshing the runtime schema',
  );
  const schema = screen.getByRole('combobox', { name: 'Schema' });
  expect(schema).toBeDisabled();
  expect(schema.closest('.ant-select')).toHaveTextContent('shared');
  fireEvent.change(screen.getByRole('textbox', { name: 'Note' }), {
    target: { value: 'retry' },
  });
  await act(async () => {
    jest.advanceTimersByTime(10);
  });
  await act(async () => {
    jest.advanceTimersByTime(SCHEMA_REFRESH_DEBOUNCE_MS);
  });
  expect(pending).toHaveLength(3);
  expect(schema).toBeDisabled();
  await act(async () => {
    pending[2].resolve(databaseSchema(['shared', 'recovered']));
  });
  await waitFor(() => expect(schema).toBeEnabled());
  expect(schema.closest('.ant-select')).toHaveTextContent('shared');
  fireEvent.mouseDown(schema);
  expect(await screen.findByText('recovered')).toBeInTheDocument();
  expect(props.addDangerToast).toHaveBeenCalledTimes(1);
});

test('failed scalar narrowing keeps Add and views unavailable until a matching response', async () => {
  const { pending } = await openDependentSchemaForm();
  await chooseDependentOption('Schema', 'shared');
  await act(async () => {
    jest.advanceTimersByTime(SCHEMA_REFRESH_DEBOUNCE_MS);
  });
  await chooseDependentOption('Semantic views', 'orders');
  expect(screen.getByRole('button', { name: /Add 1 view/ })).toBeEnabled();
  await chooseDependentOption('Database', 'second');
  await act(async () => {
    jest.advanceTimersByTime(SCHEMA_REFRESH_DEBOUNCE_MS);
  });
  await act(async () => {
    pending[1].reject(new Error('offline'));
  });
  expect(
    screen.getByRole('combobox', { name: 'Semantic views' }),
  ).toBeDisabled();
  const viewsBefore = viewsRequests().length;
  fireEvent.change(screen.getByRole('textbox', { name: 'Note' }), {
    target: { value: 'retry' },
  });
  await act(async () => {
    jest.advanceTimersByTime(10 + SCHEMA_REFRESH_DEBOUNCE_MS);
  });
  expect(viewsRequests()).toHaveLength(viewsBefore);
  expect(
    screen.getByRole('combobox', { name: 'Semantic views' }),
  ).toBeDisabled();
  expect(screen.getByRole('button', { name: 'Add' })).toBeDisabled();
  await act(async () => {
    pending[2].resolve(databaseSchema(['shared', 'new_only']));
  });
  expect(screen.getByRole('combobox', { name: 'Schema' })).toBeEnabled();
});

test('manual text entered while options are stale survives an empty-enum refresh', async () => {
  const { pending } = await openDependentSchemaForm(() => ({
    ...databaseSchema([]),
    required: ['database'],
  }));
  await chooseDependentOption('Database', 'second');
  const schema = screen.getByRole('textbox', { name: 'Schema' });
  expect(schema).toBeEnabled();
  fireEvent.change(schema, { target: { value: 'manual_schema' } });
  await act(async () => {
    jest.advanceTimersByTime(10);
  });
  await act(async () => {
    jest.advanceTimersByTime(SCHEMA_REFRESH_DEBOUNCE_MS);
  });
  await act(async () => {
    jest.advanceTimersByTime(SCHEMA_REFRESH_DEBOUNCE_MS);
  });
  expect(pending).toHaveLength(2);
  expect(schema).toHaveValue('manual_schema');
  await act(async () => {
    pending[1].resolve({ ...databaseSchema([]), required: ['database'] });
  });
  expect(screen.getByRole('textbox', { name: 'Schema' })).toHaveValue(
    'manual_schema',
  );
});

test('reconciliation retains manual text for empty enums and clears old selections', () => {
  const emptyEnum = databaseSchema([]);
  expect(
    reconcileDynamicFieldValues(
      { database: 'second', schema: 'manual_schema' },
      emptyEnum,
      emptyEnum,
    ),
  ).toEqual({ database: 'second', schema: 'manual_schema' });
  expect(
    reconcileDynamicFieldValues(
      { database: 'second', schema: 'old_only' },
      databaseSchema(['old_only']),
      emptyEnum,
    ),
  ).toEqual({ database: 'second' });
  expect(
    reconcileDynamicFieldValues(
      { database: 'third', schema: 'manual_schema' },
      emptyEnum,
      databaseSchema(['third_only']),
    ),
  ).toEqual({ database: 'third' });
});

test('a refresh response without a schema reports failure and permits one retry', async () => {
  const { pending, props } = await openDependentSchemaForm();
  await chooseDependentOption('Database', 'second');
  await act(async () => {
    jest.advanceTimersByTime(SCHEMA_REFRESH_DEBOUNCE_MS);
  });
  await act(async () => {
    pending[1].resolve(null);
  });
  expect(props.addDangerToast).toHaveBeenCalledWith(
    'An error occurred while refreshing the runtime schema',
  );
  expect(screen.getByRole('combobox', { name: 'Schema' })).toBeDisabled();
  fireEvent.change(screen.getByRole('textbox', { name: 'Note' }), {
    target: { value: 'retry' },
  });
  await act(async () => {
    jest.advanceTimersByTime(10 + SCHEMA_REFRESH_DEBOUNCE_MS);
  });
  expect(pending).toHaveLength(3);
});

test.each([{ values: ['new_only'] }, { values: [] }])(
  'dependent selection is cleared against matching enum $values',
  async ({ values }) => {
    const consoleError = jest.spyOn(console, 'error');
    const { pending } = await openDependentSchemaForm();
    await chooseDependentOption('Schema', 'old_only');
    await chooseDependentOption('Database', 'second');
    await act(async () => {
      jest.advanceTimersByTime(SCHEMA_REFRESH_DEBOUNCE_MS);
    });
    await act(async () => {
      pending[1].resolve(databaseSchema(values));
    });
    expect(selectedTag('old_only')).toBeNull();
    if (values.length === 0)
      expect(screen.getByRole('textbox', { name: 'Schema' })).toHaveValue('');
    const hookOrderChanged = consoleError.mock.calls.some(args =>
      String(args[0]).includes('change in the order of Hooks'),
    );
    consoleError.mockRestore();
    expect(hookOrderChanged).toBe(false);
  },
);

test('dependent options are unavailable when a dependency is cleared', async () => {
  const { pending } = await openDependentSchemaForm();
  const database = screen.getByRole('combobox', { name: 'Database' });
  const clear = database
    .closest('.ant-select')
    ?.querySelector('.ant-select-clear');
  expect(clear).toBeTruthy();
  if (clear) fireEvent.click(clear);
  await act(async () => {
    jest.advanceTimersByTime(10);
  });
  expect(database.closest('.ant-select')).not.toHaveTextContent('first');
  const schema = screen.getByRole('combobox', { name: 'Schema' });
  expect(schema).toBeDisabled();
  await act(async () => {
    jest.advanceTimersByTime(SCHEMA_REFRESH_DEBOUNCE_MS);
  });
  expect(pending).toHaveLength(1);
  expect(schema).toBeDisabled();
  await chooseDependentOption('Database', 'third');
  await act(async () => {
    jest.advanceTimersByTime(SCHEMA_REFRESH_DEBOUNCE_MS);
  });
  await act(async () => {
    pending[1].resolve(databaseSchema(['third_only']));
  });
  await waitFor(() => expect(schema).toBeEnabled());
});

const optionalDatabaseSchema = (schemas: string[]) => ({
  ...databaseSchema(schemas),
  required: ['schema'],
});

test('clearing an optional dependency on a valid form refreshes options and fetches views', async () => {
  const { pending } = await openDependentSchemaForm(optionalDatabaseSchema);
  await chooseDependentOption('Schema', 'shared');
  const database = screen.getByRole('combobox', { name: 'Database' });
  const clear = database
    .closest('.ant-select')
    ?.querySelector('.ant-select-clear');
  expect(clear).toBeTruthy();
  if (clear) fireEvent.click(clear);
  await act(async () => {
    jest.advanceTimersByTime(10);
  });
  const schema = screen.getByRole('combobox', { name: 'Schema' });
  expect(schema).toBeDisabled();
  await act(async () => {
    jest.advanceTimersByTime(SCHEMA_REFRESH_DEBOUNCE_MS);
  });
  // The optional dependency is empty but the form is valid, so the options
  // must be refreshed for that state rather than stay unavailable forever.
  expect(pending).toHaveLength(2);
  await act(async () => {
    pending[1].resolve(optionalDatabaseSchema(['shared']));
  });
  await waitFor(() => expect(schema).toBeEnabled());
  await act(async () => {
    jest.advanceTimersByTime(SCHEMA_REFRESH_DEBOUNCE_MS);
  });
  await waitFor(() =>
    expect(
      viewsRequests().some(
        ({ jsonPayload }: { jsonPayload: { runtime_data?: unknown } }) =>
          (jsonPayload.runtime_data as Record<string, unknown> | undefined)
            ?.database == null,
      ),
    ).toBe(true),
  );
});

test('a dependency satisfied by its schema default refreshes dependent options', async () => {
  jest.useFakeTimers();
  const pending: PendingSchema[] = [];
  const base = databaseSchema(['shared']);
  const initial = {
    ...base,
    properties: {
      ...base.properties,
      database: { ...base.properties.database, default: 'first' },
    },
  };
  mockLayerWithSchema(initial, {
    '/api/v1/semantic_layer/layer-1/schema/runtime': (payload: unknown) => {
      if (!(payload as { runtime_data?: unknown })?.runtime_data) {
        return Promise.resolve({ json: { result: initial } });
      }
      return new Promise((resolve, reject) => {
        pending.push({
          resolve: schema => resolve({ json: { result: schema } }),
          reject,
        });
      });
    },
  });
  render(<AddSemanticViewModal {...createProps()} />);
  await chooseDependentOption('Semantic layer', 'Snowflake SL');
  await chooseDependentOption('Schema', 'shared');
  await act(async () => {
    jest.advanceTimersByTime(SCHEMA_REFRESH_DEBOUNCE_MS);
  });
  expect(pending).toHaveLength(1);
  // The default is not sent; the provider applies it for the absent key.
  const refreshPayloads = mockedPost.mock.calls
    .map(([request]) => request)
    .filter(
      ({ endpoint, jsonPayload }) =>
        endpoint === '/api/v1/semantic_layer/layer-1/schema/runtime' &&
        jsonPayload?.runtime_data,
    );
  expect(refreshPayloads.at(-1).jsonPayload.runtime_data).toEqual({
    schema: 'shared',
  });
  await act(async () => {
    pending[0].resolve(initial);
  });
  await waitFor(() =>
    expect(screen.getByRole('combobox', { name: 'Schema' })).toBeEnabled(),
  );
});

test('an empty optional dependency does not block a required dependent field', async () => {
  jest.useFakeTimers();
  const pending: PendingSchema[] = [];
  const initial = optionalDatabaseSchema(['shared']);
  mockLayerWithSchema(initial, {
    '/api/v1/semantic_layer/layer-1/schema/runtime': (payload: unknown) => {
      if (!(payload as { runtime_data?: unknown })?.runtime_data) {
        return Promise.resolve({ json: { result: initial } });
      }
      return new Promise((resolve, reject) => {
        pending.push({
          resolve: schema => resolve({ json: { result: schema } }),
          reject,
        });
      });
    },
  });
  render(<AddSemanticViewModal {...createProps()} />);
  await chooseDependentOption('Semantic layer', 'Snowflake SL');
  // The only error is the required dependent field; the optional dependency
  // is empty, so its options must still load instead of staying disabled.
  await act(async () => {
    jest.advanceTimersByTime(10);
  });
  await act(async () => {
    jest.advanceTimersByTime(SCHEMA_REFRESH_DEBOUNCE_MS);
  });
  expect(pending).toHaveLength(1);
  await act(async () => {
    pending[0].resolve(optionalDatabaseSchema(['no_database']));
  });
  const schema = screen.getByRole('combobox', { name: 'Schema' });
  await waitFor(() => expect(schema).toBeEnabled());
  fireEvent.mouseDown(schema);
  expect(await screen.findByText('no_database')).toBeInTheDocument();
});

test('a refresh that drops the dependent value keeps the new options available', async () => {
  const { pending } = await openDependentSchemaForm(optionalDatabaseSchema);
  await chooseDependentOption('Schema', 'old_only');
  const database = screen.getByRole('combobox', { name: 'Database' });
  const clear = database
    .closest('.ant-select')
    ?.querySelector('.ant-select-clear');
  if (clear) fireEvent.click(clear);
  await act(async () => {
    jest.advanceTimersByTime(10);
  });
  await act(async () => {
    jest.advanceTimersByTime(SCHEMA_REFRESH_DEBOUNCE_MS);
  });
  expect(pending).toHaveLength(2);
  await act(async () => {
    pending[1].resolve(optionalDatabaseSchema(['no_database']));
  });
  // Reconcile drops old_only, leaving the required dependent field empty;
  // that error must not hide the options the refresh just loaded.
  await act(async () => {
    jest.advanceTimersByTime(10);
  });
  const schema = screen.getByRole('combobox', { name: 'Schema' });
  await waitFor(() => expect(schema).toBeEnabled());
  expect(selectedTag('old_only')).toBeNull();
});

test('a self-dependent required field stays selectable when the form opens', async () => {
  jest.useFakeTimers();
  // MetricFlow's mode picker depends on its own value and is required.
  const modeSchema = {
    type: 'object',
    required: ['mode'],
    properties: {
      mode: {
        type: 'string',
        title: 'Mode',
        enum: ['full', 'cube'],
        'x-enumNames': ['Full semantic layer', 'Cube'],
        'x-dynamic': true,
        'x-dependsOn': ['mode'],
      },
    },
  };
  mockLayerWithSchema(modeSchema);
  render(<AddSemanticViewModal {...createProps()} />);
  await chooseDependentOption('Semantic layer', 'Snowflake SL');
  await act(async () => {
    jest.advanceTimersByTime(10);
  });
  const mode = await screen.findByRole('combobox', { name: 'Mode' });
  expect(mode).toBeEnabled();
  await chooseDependentOption('Mode', 'Full semantic layer');
  expect(mode.closest('.ant-select')).toHaveTextContent('Full semantic layer');
  expect(mode).toBeEnabled();
  await act(async () => {
    jest.advanceTimersByTime(SCHEMA_REFRESH_DEBOUNCE_MS);
  });
  expect(mode).toBeEnabled();
});

test('a dependency change cancels views queued for the previous dependency state', async () => {
  const { pending } = await openDependentSchemaForm();
  await chooseDependentOption('Schema', 'shared');
  // Views for {database: first, schema: shared} are queued but not yet sent.
  await chooseDependentOption('Database', 'second');
  const sentBefore = viewsRequests().length;
  await act(async () => {
    jest.advanceTimersByTime(SCHEMA_REFRESH_DEBOUNCE_MS);
  });
  const staleViewRequests = viewsRequests()
    .slice(sentBefore)
    .filter(
      ({ jsonPayload }: { jsonPayload: { runtime_data?: unknown } }) =>
        (jsonPayload.runtime_data as Record<string, unknown>)?.database ===
        'first',
    );
  expect(staleViewRequests).toHaveLength(0);
  expect(pending).toHaveLength(2);
});

test('a dependency change discards an in-flight views response', async () => {
  const { pending } = await openDependentSchemaForm();
  const originalPost = mockedPost.getMockImplementation();
  let finishViews: (() => void) | undefined;
  let viewsCall = 0;
  mockedPost.mockImplementation((request: { endpoint: string }) => {
    if (request.endpoint === '/api/v1/semantic_layer/layer-1/views') {
      viewsCall += 1;
      if (viewsCall === 1) {
        return Promise.resolve({
          json: { result: [{ name: 'old_view', already_added: false }] },
        });
      }
      return new Promise(resolve => {
        finishViews = () =>
          resolve({
            json: { result: [{ name: 'old_view', already_added: false }] },
          });
      });
    }
    return originalPost?.(request);
  });
  await chooseDependentOption('Schema', 'shared');
  await act(async () => {
    jest.advanceTimersByTime(SCHEMA_REFRESH_DEBOUNCE_MS);
  });
  await chooseDependentOption('Semantic views', 'old_view');
  expect(screen.getByRole('button', { name: /Add 1 view/ })).toBeEnabled();
  fireEvent.change(screen.getByRole('textbox', { name: 'Note' }), {
    target: { value: 'new request' },
  });
  await act(async () => {
    jest.advanceTimersByTime(10);
  });
  await act(async () => {
    jest.advanceTimersByTime(SCHEMA_REFRESH_DEBOUNCE_MS);
  });
  expect(viewsCall).toBe(2);
  expect(finishViews).toBeDefined();
  await chooseDependentOption('Database', 'second');
  expect(screen.getByRole('button', { name: 'Add' })).toBeDisabled();
  await act(async () => {
    finishViews?.();
  });
  expect(selectedTag('old_view')).toBeNull();
  expect(
    screen.getByRole('combobox', { name: 'Semantic views' }),
  ).toBeDisabled();
  expect(screen.getByRole('button', { name: 'Add' })).toBeDisabled();
  await act(async () => {
    jest.advanceTimersByTime(SCHEMA_REFRESH_DEBOUNCE_MS);
  });
  expect(pending).toHaveLength(2);
  expect(screen.getByRole('button', { name: 'Add' })).toBeDisabled();
});

test('closing and reopening clears stale dependent-option state', async () => {
  const { props, rerender } = await openDependentSchemaForm();
  await chooseDependentOption('Database', 'second');
  expect(screen.getByRole('combobox', { name: 'Schema' })).toBeDisabled();
  rerender(<AddSemanticViewModal {...props} show={false} />);
  rerender(<AddSemanticViewModal {...props} />);
  await chooseDependentOption('Semantic layer', 'Snowflake SL');
  expect(screen.getByRole('combobox', { name: 'Schema' })).toBeEnabled();
});

test('switching layers clears stale dependent-option state', async () => {
  jest.useFakeTimers();
  const schema = databaseSchema(['shared']);
  mockLayerWithSchema(schema, {
    '/api/v1/semantic_layer/layer-2/schema/runtime': () =>
      Promise.resolve({ json: { result: schema } }),
  });
  mockedGet.mockResolvedValue({
    json: {
      result: [
        { uuid: 'layer-1', name: 'Snowflake SL' },
        { uuid: 'layer-2', name: 'Second SL' },
      ],
    },
  });
  render(<AddSemanticViewModal {...createProps()} />);
  await chooseDependentOption('Semantic layer', 'Snowflake SL');
  await chooseDependentOption('Database', 'first');
  expect(screen.getByRole('combobox', { name: 'Schema' })).toBeDisabled();
  await chooseDependentOption('Semantic layer', 'Second SL');
  expect(screen.getByRole('combobox', { name: 'Schema' })).toBeEnabled();
});

test('a persistently failing refresh retries once, not on every edit', async () => {
  const { pending, props } = await openDependentSchemaForm();
  await chooseDependentOption('Schema', 'shared');
  await chooseDependentOption('Database', 'second');
  await act(async () => {
    jest.advanceTimersByTime(SCHEMA_REFRESH_DEBOUNCE_MS);
  });
  expect(pending).toHaveLength(2);
  await act(async () => {
    pending[1].reject(new Error('refresh boom'));
  });

  const note = screen.getByRole('textbox', { name: 'Note' });
  fireEvent.change(note, { target: { value: 'retry' } });
  await act(async () => {
    jest.advanceTimersByTime(10 + SCHEMA_REFRESH_DEBOUNCE_MS);
  });
  expect(pending).toHaveLength(3);
  await act(async () => {
    pending[2].reject(new Error('refresh boom'));
  });

  // More edits in the same dependency state must not schedule a third attempt
  // or fetch views for the stale options.
  const viewsBefore = viewsRequests().length;
  fireEvent.change(note, { target: { value: 'another edit' } });
  await act(async () => {
    jest.advanceTimersByTime(10 + SCHEMA_REFRESH_DEBOUNCE_MS);
  });
  expect(pending).toHaveLength(3);
  expect(viewsRequests()).toHaveLength(viewsBefore);
  expect(
    props.addDangerToast.mock.calls.filter(([msg]) =>
      String(msg).includes('refreshing the runtime schema'),
    ),
  ).toHaveLength(1);
});

test('a superseded refresh failure cannot toast or clobber a newer response', async () => {
  const { pending, props } = await openDependentSchemaForm();
  await chooseDependentOption('Schema', 'shared');
  await chooseDependentOption('Database', 'second');
  await act(async () => {
    jest.advanceTimersByTime(SCHEMA_REFRESH_DEBOUNCE_MS);
  });
  await chooseDependentOption('Database', 'third');
  await act(async () => {
    jest.advanceTimersByTime(SCHEMA_REFRESH_DEBOUNCE_MS);
  });
  expect(pending).toHaveLength(3);
  await act(async () => {
    pending[2].resolve(databaseSchema(['shared', 'third_only']));
  });
  const schema = screen.getByRole('combobox', { name: 'Schema' });
  expect(schema.closest('.ant-select')).toHaveTextContent('shared');
  await act(async () => {
    pending[1].reject(new Error('stale refresh boom'));
  });
  expect(props.addDangerToast).not.toHaveBeenCalled();
  expect(schema.closest('.ant-select')).toHaveTextContent('shared');
  fireEvent.mouseDown(schema);
  expect(await screen.findByText('third_only')).toBeInTheDocument();
});

test('setup guidance distinguishes pending and empty layers for readers', async () => {
  let resolveLayers!: (value: { json: { result: [] } }) => void;
  mockedGet.mockReturnValue(
    new Promise(resolve => {
      resolveLayers = resolve;
    }),
  );
  render(<AddSemanticViewModal {...createProps()} />);
  expect(screen.getByRole('status')).toHaveTextContent(
    'Loading semantic layers',
  );
  expect(screen.queryByText(/Ask your administrator/)).not.toBeInTheDocument();
  await act(async () => resolveLayers({ json: { result: [] } }));
  expect(
    await screen.findByText(
      /Ask your administrator to set up a semantic layer or grant you access/,
    ),
  ).toBeInTheDocument();
  expect(
    screen.queryByRole('button', { name: 'Connect a semantic layer' }),
  ).not.toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Add' })).toBeDisabled();
});

test('setup guidance offers direct creation only when a caller supplies the action', async () => {
  mockedGet.mockResolvedValue({ json: { result: [] } });
  const onCreateLayer = jest.fn();
  render(
    <AddSemanticViewModal {...createProps()} onCreateLayer={onCreateLayer} />,
  );
  await userEvent.click(
    await screen.findByRole('button', { name: 'Connect a semantic layer' }),
  );
  expect(onCreateLayer).toHaveBeenCalledTimes(1);
  expect(mockedPost).not.toHaveBeenCalled();
});

test.each([
  {},
  { result: null },
  { result: {} },
  { result: [{ name: 'missing id' }] },
])('setup guidance treats malformed layer data as an error: %j', async json => {
  mockedGet.mockResolvedValue({ json });
  render(<AddSemanticViewModal {...createProps()} />);
  expect(await screen.findByRole('alert')).toHaveTextContent(
    'Unable to load semantic layers',
  );
  expect(
    screen.queryByText(/No semantic layers are available/),
  ).not.toBeInTheDocument();
});

test.each([403, 404, 500])(
  'setup guidance retries a failed %s read without diagnosing installation',
  async status => {
    mockedGet
      .mockRejectedValueOnce({ status })
      .mockResolvedValueOnce({ json: { result: [] } });
    render(<AddSemanticViewModal {...createProps()} />);
    expect(await screen.findByRole('alert')).toHaveTextContent(
      'Unable to load semantic layers',
    );
    expect(
      screen.queryByText(/No semantic layers are available/),
    ).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: 'Try again' }));
    expect(
      await screen.findByText(/No semantic layers are available to you/),
    ).toBeInTheDocument();
    expect(mockedGet).toHaveBeenCalledTimes(2);
  },
);

test.each(['resolve', 'reject'])(
  'setup guidance ignores stale layer %s after reopening',
  async settlement => {
    let resolveOld!: (value: { json: { result: [] } }) => void;
    let rejectOld!: (error: Error) => void;
    mockedGet
      .mockReturnValueOnce(
        new Promise((resolve, reject) => {
          resolveOld = resolve;
          rejectOld = reject;
        }),
      )
      .mockResolvedValueOnce({
        json: { result: [{ uuid: 'current', name: 'Current layer' }] },
      });
    const props = createProps();
    const { rerender } = render(<AddSemanticViewModal {...props} />);
    rerender(<AddSemanticViewModal {...props} show={false} />);
    rerender(<AddSemanticViewModal {...props} />);
    await waitFor(() => expect(mockedGet).toHaveBeenCalledTimes(2));
    await act(async () => {
      if (settlement === 'resolve') resolveOld({ json: { result: [] } });
      else rejectOld(new Error('stale request'));
    });
    await userEvent.click(
      screen.getByRole('combobox', { name: 'Semantic layer' }),
    );
    expect(await screen.findByText('Current layer')).toBeInTheDocument();
    expect(
      screen.queryByText(/No semantic layers are available/),
    ).not.toBeInTheDocument();
    expect(props.addDangerToast).not.toHaveBeenCalled();
  },
);

test.each([
  undefined,
  null,
  '',
  '   ',
  '/relative',
  'https://',
  'https:example.org',
  '//example.org/docs',
  // Deliberately unsafe input: the link must reject executable URLs.
  // eslint-disable-next-line no-script-url
  'javascript:alert(1)',
  'data:text/html,test',
  'https://user:secret@example.org/docs',
  123,
])('hides an unset or unsafe URL: %p', async url => {
  mockSemanticDocsUrl = url;
  mockedGet.mockReset().mockResolvedValue({ json: { result: [] } });
  render(<AddSemanticViewModal {...createProps()} />);
  await screen.findByText(/No semantic layer/);
  expect(
    screen.queryByRole('link', { name: 'Semantic layer setup guide' }),
  ).not.toBeInTheDocument();
});

test.each(['https://docs.example.org/setup', 'http://docs.example.org/setup'])(
  'keeps the configured help link available while loading and after failure: %s',
  async url => {
    mockSemanticDocsUrl = url;
    let reject!: (reason: Error) => void;
    mockedGet.mockReset().mockReturnValue(
      new Promise((_, rejectRequest) => {
        reject = rejectRequest;
      }),
    );
    render(<AddSemanticViewModal {...createProps()} />);
    const link = screen.getByRole('link', {
      name: 'Semantic layer setup guide',
    });
    expect(link).toHaveAttribute('href', url);
    expect(link).toHaveAttribute('target', '_blank');
    expect(link).toHaveAttribute('rel', 'noopener noreferrer');
    await act(async () => reject(new Error('private detail')));
    expect(screen.getByRole('alert')).toHaveTextContent('Unable to load');
    expect(
      screen.getByRole('link', { name: 'Semantic layer setup guide' }),
    ).toHaveAttribute('href', url);
    expect(screen.queryByText('private detail')).not.toBeInTheDocument();
  },
);

test.each(['runtime', 'views'])(
  'offers OAuth and retries when %s discovery needs a personal token',
  async stage => {
    mockedGet.mockResolvedValue({
      json: { result: [{ uuid: 'layer-1', name: 'Personal layer' }] },
    });
    let needsAuthentication = true;
    const authorizationUrl = '/api/v1/semantic_layer/layer-1/oauth2/connect';
    mockedPost.mockImplementation(({ endpoint }: { endpoint: string }) => {
      const isRuntime = endpoint.endsWith('/schema/runtime');
      if (
        needsAuthentication &&
        (isRuntime ? stage === 'runtime' : stage === 'views')
      ) {
        return Promise.reject({
          response: new Response(
            JSON.stringify({
              errors: [
                {
                  error_type: 'OAUTH2_REDIRECT',
                  message: 'Authorization needed',
                  level: 'warning',
                  extra: { url: authorizationUrl, tab_id: 'personal-flow' },
                },
              ],
            }),
            { status: 403, headers: { 'Content-Type': 'application/json' } },
          ),
        });
      }
      return Promise.resolve({
        json: {
          result: isRuntime
            ? { properties: {} }
            : [{ name: 'orders', already_added: false }],
        },
      });
    });
    const props = createProps();
    render(<AddSemanticViewModal {...props} />);
    await selectOption('Semantic layer', 'Personal layer');
    const authorize = await screen.findByRole('link', {
      name: 'provide authorization',
    });
    expect(authorize).toHaveAttribute('href', authorizationUrl);
    expect(props.addDangerToast).not.toHaveBeenCalled();
    needsAuthentication = false;
    await act(async () => {
      window.dispatchEvent(
        new StorageEvent('storage', {
          key: 'oauth2_auth_complete',
          newValue: JSON.stringify({ tabId: 'personal-flow' }),
        }),
      );
    });
    await waitFor(() =>
      expect(
        screen.queryByRole('link', { name: 'provide authorization' }),
      ).not.toBeInTheDocument(),
    );
    await selectOption('Semantic views', 'orders');
    expect(screen.getByRole('button', { name: 'Add 1 view(s)' })).toBeEnabled();
  },
);
test('re-selection saves fields on the original view ID without creating another view', async () => {
  mockedGet.mockResolvedValue({
    json: { result: [{ uuid: 'layer-1', name: 'MF' }] },
  });
  mockedPost.mockImplementation(({ endpoint }: { endpoint: string }) =>
    Promise.resolve({
      json: {
        result: endpoint.endsWith('/schema/runtime')
          ? { properties: {} }
          : [{ name: 'saved', already_added: true }],
      },
    }),
  );
  const put = jest
    .spyOn(SupersetClient, 'put')
    .mockResolvedValue({ json: { id: 9 } } as never);
  const props = createProps();
  render(
    <AddSemanticViewModal
      {...props}
      existingView={{ id: 9, name: 'saved', semantic_layer_uuid: 'layer-1' }}
    />,
  );
  await waitFor(() =>
    expect(screen.getByRole('button', { name: 'Save fields' })).toBeEnabled(),
  );
  await userEvent.click(screen.getByRole('button', { name: 'Save fields' }));
  await waitFor(() =>
    expect(put).toHaveBeenCalledWith({
      endpoint: '/api/v1/semantic_view/9',
      jsonPayload: { configuration: {} },
    }),
  );
  expect(mockedPost).not.toHaveBeenCalledWith(
    expect.objectContaining({ endpoint: '/api/v1/semantic_view/' }),
  );
  expect(props.onSuccess).toHaveBeenCalledTimes(1);
  put.mockRestore();
});

test('re-selection cannot save when only a different view resolves', async () => {
  mockedGet.mockResolvedValue({
    json: { result: [{ uuid: 'layer-1', name: 'MF' }] },
  });
  mockedPost.mockImplementation(({ endpoint }: { endpoint: string }) =>
    Promise.resolve({
      json: {
        result: endpoint.endsWith('/schema/runtime')
          ? { properties: {} }
          : [{ name: 'different', already_added: false }],
      },
    }),
  );
  render(
    <AddSemanticViewModal
      {...createProps()}
      existingView={{ id: 9, name: 'saved', semantic_layer_uuid: 'layer-1' }}
    />,
  );
  await waitFor(() =>
    expect(mockedPost).toHaveBeenCalledWith(
      expect.objectContaining({
        endpoint: '/api/v1/semantic_layer/layer-1/views',
      }),
    ),
  );
  await waitFor(() =>
    expect(
      screen.queryByText('Loading semantic views…'),
    ).not.toBeInTheDocument(),
  );
  expect(screen.getByRole('button', { name: 'Save fields' })).toBeDisabled();
});

test('runtime schema authorization retries with the latest nondependency edits', async () => {
  const { pending, props } = await openDependentSchemaForm();
  await chooseDependentOption('Database', 'second');
  await act(async () => {
    jest.advanceTimersByTime(SCHEMA_REFRESH_DEBOUNCE_MS);
    pending[1].reject({
      response: new Response(
        JSON.stringify({
          errors: [
            {
              error_type: 'OAUTH2_REDIRECT',
              message: 'Authorization needed',
              level: 'warning',
              extra: { url: '/connect', tab_id: 'runtime-flow' },
            },
          ],
        }),
        { status: 403, headers: { 'Content-Type': 'application/json' } },
      ),
    });
  });
  await screen.findByRole('link', { name: 'provide authorization' });
  fireEvent.change(screen.getByRole('textbox', { name: 'Note' }), {
    target: { value: 'keep this edit' },
  });
  await act(async () => {
    jest.advanceTimersByTime(10);
  });
  await act(async () => {
    window.dispatchEvent(
      new StorageEvent('storage', {
        key: 'oauth2_auth_complete',
        newValue: JSON.stringify({ tabId: 'runtime-flow' }),
      }),
    );
    jest.advanceTimersByTime(SCHEMA_REFRESH_DEBOUNCE_MS);
  });
  expect(screen.getByRole('textbox', { name: 'Note' })).toHaveValue(
    'keep this edit',
  );
  expect(mockedPost).toHaveBeenLastCalledWith({
    endpoint: '/api/v1/semantic_layer/layer-1/schema/runtime',
    jsonPayload: {
      runtime_data: expect.objectContaining({
        database: 'second',
        note: 'keep this edit',
      }),
    },
  });
  await act(async () => {
    pending[2].resolve(databaseSchema(['shared']));
  });
  expect(props.addDangerToast).not.toHaveBeenCalled();
});

test.each([
  { partial: false, interrupt: 'none' },
  { partial: true, interrupt: 'none' },
  { partial: true, interrupt: 'close' },
  { partial: true, interrupt: 'layer' },
  { partial: true, interrupt: 'configuration' },
  { partial: false, interrupt: 'selection' },
  { partial: true, interrupt: 'selection_add' },
])(
  'resumes pending Add after OAuth (partial=$partial, interrupt=$interrupt)',
  async ({ partial, interrupt }) => {
    const props = createProps();
    let needsAuthentication = true;
    mockedGet.mockResolvedValue({
      json: {
        result: [
          { uuid: 'layer-1', name: 'Personal layer' },
          { uuid: 'layer-2', name: 'Other layer' },
        ],
      },
    });
    mockedPost.mockImplementation(({ endpoint }: { endpoint: string }) => {
      if (endpoint.endsWith('/schema/runtime'))
        return Promise.resolve({
          json: {
            result: {
              properties: { note: { type: 'string', title: 'Note' } },
            },
          },
        });
      if (endpoint.endsWith('/views'))
        return Promise.resolve({
          json: {
            result: [
              {
                name: 'orders',
                already_added: partial && !needsAuthentication,
              },
              { name: 'customers', already_added: false },
              { name: 'products', already_added: false },
            ],
          },
        });
      if (needsAuthentication)
        return Promise.reject({
          response: new Response(
            JSON.stringify({
              errors: [
                {
                  error_type: 'OAUTH2_REDIRECT',
                  message: 'Authorization needed',
                  level: 'warning',
                  extra: { url: '/connect', tab_id: 'add-flow' },
                },
              ],
              result: {
                created: partial
                  ? [{ uuid: 'orders-uuid', name: 'orders' }]
                  : [],
                errors: [],
              },
            }),
            { status: 403, headers: { 'Content-Type': 'application/json' } },
          ),
        });
      return Promise.resolve({
        json: {
          result: {
            created: (partial ? ['customers'] : ['orders', 'customers']).map(
              name => ({ uuid: `${name}-uuid`, name }),
            ),
          },
        },
      });
    });
    const { rerender } = render(<AddSemanticViewModal {...props} />);
    await selectOption('Semantic layer', 'Personal layer');
    fireEvent.change(await screen.findByRole('textbox', { name: 'Note' }), {
      target: { value: 'initial settings' },
    });
    await waitFor(() =>
      expect(
        screen.getByRole('combobox', { name: 'Semantic views' }),
      ).toBeEnabled(),
    );
    await selectOption('Semantic views', 'orders');
    await selectOption('Semantic views', 'customers');
    await userEvent.click(
      screen.getByRole('button', { name: 'Add 2 view(s)' }),
    );
    expect(
      await screen.findByRole('link', { name: 'provide authorization' }),
    ).toHaveAttribute('href', '/connect');
    expect(props.addDangerToast).not.toHaveBeenCalled();
    expect(props.onHide).not.toHaveBeenCalled();
    expect(props.onSuccess).toHaveBeenCalledTimes(partial ? 1 : 0);
    needsAuthentication = false;
    if (interrupt === 'close')
      rerender(<AddSemanticViewModal {...props} show={false} />);
    if (interrupt === 'layer')
      await selectOption('Semantic layer', 'Other layer');
    if (interrupt === 'selection') {
      await userEvent.click(
        screen.getByRole('combobox', { name: 'Semantic views' }),
      );
      await userEvent.click(screen.getByRole('option', { name: 'orders' }));
      await userEvent.click(screen.getByRole('textbox', { name: 'Note' }));
      expect(
        screen.getByRole('button', { name: 'Add 1 view(s)' }),
      ).toBeEnabled();
    }
    if (interrupt === 'selection_add') {
      await selectOption('Semantic views', 'products');
      await userEvent.click(screen.getByRole('textbox', { name: 'Note' }));
      expect(
        screen.getByRole('button', { name: 'Add 2 view(s)' }),
      ).toBeEnabled();
    }
    if (interrupt === 'configuration') {
      fireEvent.change(screen.getByRole('textbox', { name: 'Note' }), {
        target: { value: 'changed settings' },
      });
      await waitFor(() =>
        expect(mockedPost).toHaveBeenCalledWith(
          expect.objectContaining({
            endpoint: '/api/v1/semantic_layer/layer-1/views',
            jsonPayload: expect.objectContaining({
              runtime_data: { note: 'changed settings' },
            }),
          }),
        ),
      );
    }
    await act(async () => {
      window.dispatchEvent(
        new StorageEvent('storage', {
          key: 'oauth2_auth_complete',
          newValue: JSON.stringify({ tabId: 'add-flow' }),
        }),
      );
    });
    await waitFor(() =>
      expect(
        screen.queryByRole('link', { name: 'provide authorization' }),
      ).not.toBeInTheDocument(),
    );
    const creationRequests = () =>
      mockedPost.mock.calls.filter(
        ([request]) => request.endpoint === '/api/v1/semantic_view/',
      );
    if (interrupt !== 'none') {
      expect(creationRequests()).toHaveLength(1);
      expect(props.onHide).not.toHaveBeenCalled();
      return;
    }
    await waitFor(() => expect(props.onHide).toHaveBeenCalledTimes(1));
    expect(creationRequests()).toHaveLength(2);
    expect(creationRequests()[1][0].jsonPayload.views).toEqual(
      (partial ? ['customers'] : ['orders', 'customers']).map(name => ({
        name,
        semantic_layer_uuid: 'layer-1',
        configuration: { note: 'initial settings' },
      })),
    );
  },
);
