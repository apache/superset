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
import fetchMock from 'fetch-mock';
import {
  fireEvent,
  render,
  screen,
  waitFor,
} from 'spec/helpers/testing-library';
import DatabaseModal from './index';

jest.mock('react-router-dom', () => ({
  ...jest.requireActual('react-router-dom'),
  useHistory: () => ({ push: jest.fn() }),
}));

jest.mock('@jsonforms/react', () => ({
  ...jest.requireActual('@jsonforms/react'),
  JsonForms: () => <input aria-label="Account" readOnly />,
}));

const TYPES_ENDPOINT = 'glob:*/api/v1/semantic_layer/types';
const SCHEMA_ENDPOINT = 'glob:*/api/v1/semantic_layer/schema/configuration';
const AVAILABLE_DB_ENDPOINT = 'glob:*/api/v1/database/available*';

beforeEach(() => {
  fetchMock.clearHistory().removeRoutes();
  fetchMock.get(
    TYPES_ENDPOINT,
    {
      result: [{ id: 'acme', name: 'Acme semantic layer', short_name: 'Acme' }],
    },
    { name: TYPES_ENDPOINT },
  );
  fetchMock.post(SCHEMA_ENDPOINT, {
    result: { type: 'object', properties: {} },
  });
  fetchMock.get(
    AVAILABLE_DB_ENDPOINT,
    {
      databases: [
        {
          engine: 'postgresql',
          name: 'PostgreSQL',
          preferred: true,
          available_drivers: ['psycopg2'],
          default_driver: 'psycopg2',
          parameters: {
            properties: { host: { description: 'Hostname', type: 'string' } },
            required: ['host'],
            type: 'object',
          },
          engine_information: {
            supports_file_upload: true,
            disable_ssh_tunneling: false,
          },
        },
      ],
    },
    { name: AVAILABLE_DB_ENDPOINT },
  );
});

const renderPicker = (props: Record<string, unknown> = {}) =>
  render(
    <DatabaseModal
      kind="connection"
      show
      onHide={jest.fn()}
      canConnectDatabase
      canConnectSemanticLayer
      {...props}
    />,
    { useRedux: true },
  );

test('kind="connection" offers databases and semantic layers on one picker', async () => {
  renderPicker();
  expect(
    await screen.findByText('Select a database or semantic layer to connect'),
  ).toBeInTheDocument();
  expect(screen.getByText('Connect data')).toBeInTheDocument();
  expect(
    await screen.findByRole('button', { name: 'PostgreSQL' }),
  ).toBeInTheDocument();
  expect(
    await screen.findByRole('button', { name: 'Acme' }),
  ).toBeInTheDocument();
  expect(
    screen.getByRole('heading', { name: 'Databases' }),
  ).toBeInTheDocument();
  expect(
    screen.getByRole('heading', { name: 'Semantic layers' }),
  ).toBeInTheDocument();
  expect(screen.getByText('Import database from file')).toBeInTheDocument();
});

test('picking a semantic layer opens its form, and Back returns to the shared picker', async () => {
  renderPicker();
  fireEvent.click(await screen.findByRole('button', { name: 'Acme' }));
  expect(
    await screen.findByText('Enter your Acme connection details'),
  ).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: 'Back' }));
  expect(
    await screen.findByText('Select a database or semantic layer to connect'),
  ).toBeInTheDocument();
  expect(
    screen.getByRole('button', { name: 'PostgreSQL' }),
  ).toBeInTheDocument();
});

test('picking a database opens the database form', async () => {
  renderPicker();
  fireEvent.click(await screen.findByRole('button', { name: 'PostgreSQL' }));
  expect(
    await screen.findByText(
      'Enter your PostgreSQL database connection details',
    ),
  ).toBeInTheDocument();
});

test('initialType opens directly on that semantic layer form', async () => {
  renderPicker({ initialType: 'acme' });
  expect(
    await screen.findByText('Enter your Acme connection details'),
  ).toBeInTheDocument();
});

test('without semantic layer access the picker lists only databases', async () => {
  renderPicker({ canConnectSemanticLayer: false });
  expect(
    await screen.findByText('Select a database to connect'),
  ).toBeInTheDocument();
  expect(screen.getByText('Connect a database')).toBeInTheDocument();
  expect(
    await screen.findByRole('button', { name: 'PostgreSQL' }),
  ).toBeInTheDocument();
  expect(fetchMock.callHistory.calls(TYPES_ENDPOINT)).toHaveLength(0);
  expect(
    screen.queryByRole('heading', { name: 'Semantic layers' }),
  ).not.toBeInTheDocument();
});

test('without database access the picker lists only semantic layers', async () => {
  renderPicker({ canConnectDatabase: false });
  expect(
    await screen.findByText('Select a semantic layer to connect'),
  ).toBeInTheDocument();
  expect(
    await screen.findByRole('button', { name: 'Acme' }),
  ).toBeInTheDocument();
  await waitFor(() =>
    expect(fetchMock.callHistory.calls(TYPES_ENDPOINT)).toHaveLength(1),
  );
  expect(fetchMock.callHistory.calls(AVAILABLE_DB_ENDPOINT)).toHaveLength(0);
  expect(
    screen.queryByText('Import database from file'),
  ).not.toBeInTheDocument();
});

test('semantic layer tiles sit right under the database tiles, above the full database list', async () => {
  renderPicker();
  await screen.findByRole('button', { name: 'Acme' });
  const semanticLayers = screen.getByRole('heading', {
    name: 'Semantic layers',
  });
  const allDatabases = screen.getByText('Or choose from all databases');
  expect(
    // eslint-disable-next-line no-bitwise
    semanticLayers.compareDocumentPosition(allDatabases) &
      Node.DOCUMENT_POSITION_FOLLOWING,
  ).toBeTruthy();
});

test('a failed database list still offers semantic layers', async () => {
  fetchMock.removeRoute(AVAILABLE_DB_ENDPOINT);
  fetchMock.get(AVAILABLE_DB_ENDPOINT, 500);
  renderPicker();
  expect(
    await screen.findByRole('button', { name: 'Acme' }),
  ).toBeInTheDocument();
});

test('opening a database engine directly does not list semantic layer types', async () => {
  renderPicker({ dbEngine: 'PostgreSQL' });
  expect(
    await screen.findByText(
      'Enter your PostgreSQL database connection details',
    ),
  ).toBeInTheDocument();
  expect(screen.getByText('Connect a database')).toBeInTheDocument();
  expect(fetchMock.callHistory.calls(TYPES_ENDPOINT)).toHaveLength(0);
});

test('after picking a database the title names the database flow', async () => {
  renderPicker();
  fireEvent.click(await screen.findByRole('button', { name: 'PostgreSQL' }));
  await screen.findByText('Enter your PostgreSQL database connection details');
  expect(screen.getByText('Connect a database')).toBeInTheDocument();
  expect(screen.queryByText('Connect data')).not.toBeInTheDocument();
});

test('with initialType the picker waits for semantic layer types, so a database pick cannot be replaced', async () => {
  let resolveTypes!: (value: object) => void;
  fetchMock.removeRoute(TYPES_ENDPOINT);
  fetchMock.get(
    TYPES_ENDPOINT,
    () =>
      new Promise(resolve => {
        resolveTypes = resolve;
      }),
  );
  renderPicker({ initialType: 'acme' });
  await waitFor(() =>
    expect(fetchMock.callHistory.calls(AVAILABLE_DB_ENDPOINT)).toHaveLength(1),
  );
  await waitFor(() => expect(resolveTypes).toBeDefined());
  expect(
    screen.queryByRole('button', { name: 'PostgreSQL' }),
  ).not.toBeInTheDocument();
  resolveTypes({
    result: [{ id: 'acme', name: 'Acme semantic layer', short_name: 'Acme' }],
  });
  expect(
    await screen.findByText('Enter your Acme connection details'),
  ).toBeInTheDocument();
});

test('after Back from a deep-linked provider, picking a database keeps the database form', async () => {
  renderPicker({ initialType: 'acme' });
  await screen.findByText('Enter your Acme connection details');
  fireEvent.click(screen.getByRole('button', { name: 'Back' }));
  fireEvent.click(await screen.findByRole('button', { name: 'PostgreSQL' }));
  expect(
    await screen.findByText(
      'Enter your PostgreSQL database connection details',
    ),
  ).toBeInTheDocument();
  await new Promise(resolve => setTimeout(resolve, 50));
  expect(
    screen.queryByText('Enter your Acme connection details'),
  ).not.toBeInTheDocument();
  expect(
    screen.getByText('Enter your PostgreSQL database connection details'),
  ).toBeInTheDocument();
});

test('a mounted modal opened on a database engine lists no semantic layer types', async () => {
  const props = {
    kind: 'connection' as const,
    onHide: jest.fn(),
    addDangerToast: jest.fn(),
    addSuccessToast: jest.fn(),
    canConnectDatabase: true,
    canConnectSemanticLayer: true,
  };
  const { rerender } = render(
    <DatabaseModal {...props} show={false} dbEngine="" />,
    { useRedux: true },
  );
  rerender(<DatabaseModal {...props} show dbEngine="PostgreSQL" />);
  expect(
    await screen.findByText(
      'Enter your PostgreSQL database connection details',
    ),
  ).toBeInTheDocument();
  expect(fetchMock.callHistory.calls(TYPES_ENDPOINT)).toHaveLength(0);
});
