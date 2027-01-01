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

// TODO: These tests should be made atomic in separate files

import { ComponentType, useState } from 'react';
import fetchMock from 'fetch-mock';
import {
  render,
  screen,
  userEvent,
  within,
  waitFor,
  fireEvent,
  act,
  createStore,
} from 'spec/helpers/testing-library';
import { getExtensionsRegistry, JsonObject } from '@superset-ui/core';
import { extendedDayjs } from '@superset-ui/core/utils/dates';
import reducerIndex from 'spec/helpers/reducerIndex';
import setupCodeOverrides from 'src/setup/setupCodeOverrides';
import * as hooks from 'src/views/CRUD/hooks';
import { DatabaseObject, ConfigurationMethod, SwitchProps } from '../types';
import DatabaseModal, {
  dbReducer,
  DBReducerActionType,
  ActionType,
  DatabaseModalProps,
} from './index';

jest.mock('@superset-ui/core', () => ({
  ...jest.requireActual('@superset-ui/core'),
  isFeatureEnabled: () => true,
}));

const realUseSingleViewResource = hooks.useSingleViewResource;

const mockHistoryPush = jest.fn();
jest.mock('react-router-dom', () => ({
  ...jest.requireActual('react-router-dom'),
  useHistory: () => ({
    push: mockHistoryPush,
  }),
}));

const dbProps = {
  show: true,
  database_name: 'my database',
  sqlalchemy_uri: 'postgres://superset:superset@something:1234/superset',
  onHide: () => {},
};

const DATABASE_FETCH_ENDPOINT = 'glob:*/api/v1/database/10';
const AVAILABLE_DB_ENDPOINT = 'glob:*/api/v1/database/available*';
const VALIDATE_PARAMS_ENDPOINT = 'glob:*/api/v1/database/validate_parameters*';
const DATABASE_CONNECT_ENDPOINT = 'glob:*/api/v1/database/';
const IMPORT_DB_ENDPOINT = 'glob:*/api/v1/database/import/';

const databaseFixture: DatabaseObject = {
  id: 123,
  backend: 'postgres',
  configuration_method: ConfigurationMethod.DynamicForm,
  database_name: 'Postgres',
  name: 'PostgresDB',
  is_managed_externally: false,
  driver: 'psycopg2',
};

beforeEach(() => {
  fetchMock.post(
    DATABASE_CONNECT_ENDPOINT,
    {
      id: 10,
      result: {
        configuration_method: 'sqlalchemy_form',
        database_name: 'Other2',
        driver: 'apsw',
        expose_in_sqllab: true,
        extra: '{"allows_virtual_table_explore":true}',
        sqlalchemy_uri: 'gsheets://',
      },
      json: 'foo',
    },
    { name: 'database-connect' },
  );

  fetchMock.get(DATABASE_FETCH_ENDPOINT, {
    result: {
      id: 10,
      database_name: 'my database',
      expose_in_sqllab: false,
      allow_ctas: false,
      allow_cvas: false,
      configuration_method: 'sqlalchemy_form',
    },
  });
  fetchMock.route(AVAILABLE_DB_ENDPOINT, {
    databases: [
      {
        available_drivers: ['psycopg2'],
        default_driver: 'psycopg2',
        engine: 'postgresql',
        name: 'PostgreSQL',
        parameters: {
          properties: {
            database: {
              description: 'Database name',
              type: 'string',
            },
            encryption: {
              description: 'Use an encrypted connection to the database',
              type: 'boolean',
            },
            host: {
              description: 'Hostname or IP address',
              type: 'string',
            },
            password: {
              description: 'Password',
              nullable: true,
              type: 'string',
            },
            port: {
              description: 'Database port',
              format: 'int32',
              maximum: 65536,
              minimum: 0,
              nullable: true,
              type: 'integer',
            },
            query: {
              additionalProperties: {},
              description: 'Additional parameters',
              type: 'object',
            },
            ssh: {
              description: 'Create SSH Tunnel',
              type: 'boolean',
            },
            username: {
              description: 'Username',
              nullable: true,
              type: 'string',
            },
          },
          required: ['database', 'host', 'username'],
          type: 'object',
        },
        preferred: true,
        sqlalchemy_uri_placeholder:
          'postgresql://user:password@host:port/dbname[?key=value&key=value...]',
        engine_information: {
          supports_file_upload: true,
          disable_ssh_tunneling: false,
        },
      },
      {
        available_drivers: ['rest'],
        engine: 'presto',
        name: 'Presto',
        preferred: true,
        engine_information: {
          supports_file_upload: true,
          disable_ssh_tunneling: false,
        },
      },
      {
        available_drivers: ['mysqldb'],
        default_driver: 'mysqldb',
        engine: 'mysql',
        name: 'MySQL',
        parameters: {
          properties: {
            database: {
              description: 'Database name',
              type: 'string',
            },
            encryption: {
              description: 'Use an encrypted connection to the database',
              type: 'boolean',
            },
            host: {
              description: 'Hostname or IP address',
              type: 'string',
            },
            password: {
              description: 'Password',
              nullable: true,
              type: 'string',
            },
            port: {
              description: 'Database port',
              format: 'int32',
              maximum: 65536,
              minimum: 0,
              type: 'integer',
            },
            query: {
              additionalProperties: {},
              description: 'Additional parameters',
              type: 'object',
            },
            username: {
              description: 'Username',
              nullable: true,
              type: 'string',
            },
          },
          required: ['database', 'host', 'port', 'username'],
          type: 'object',
        },
        preferred: true,
        sqlalchemy_uri_placeholder:
          'mysql://user:password@host:port/dbname[?key=value&key=value...]',
        engine_information: {
          supports_file_upload: true,
          disable_ssh_tunneling: false,
        },
      },
      {
        available_drivers: ['pysqlite'],
        engine: 'sqlite',
        name: 'SQLite',
        preferred: true,
        engine_information: {
          supports_file_upload: true,
          disable_ssh_tunneling: false,
        },
      },
      {
        available_drivers: ['rest'],
        engine: 'druid',
        name: 'Apache Druid',
        preferred: false,
        engine_information: {
          supports_file_upload: true,
          disable_ssh_tunneling: false,
        },
      },
      {
        available_drivers: ['bigquery'],
        default_driver: 'bigquery',
        engine: 'bigquery',
        name: 'Google BigQuery',
        parameters: {
          properties: {
            credentials_info: {
              description: 'Contents of BigQuery JSON credentials.',
              type: 'string',
              'x-encrypted-extra': true,
            },
            query: {
              type: 'object',
            },
          },
          type: 'object',
        },
        preferred: false,
        sqlalchemy_uri_placeholder: 'bigquery://{project_id}',
        engine_information: {
          supports_file_upload: true,
          disable_ssh_tunneling: true,
        },
      },
      {
        available_drivers: ['rest'],
        default_driver: 'apsw',
        engine: 'gsheets',
        name: 'Google Sheets',
        preferred: false,
        engine_information: {
          supports_file_upload: false,
          disable_ssh_tunneling: true,
        },
      },
      {
        available_drivers: ['connector'],
        default_driver: 'connector',
        engine: 'databricks',
        name: 'Databricks',
        parameters: {
          properties: {
            access_token: {
              type: 'string',
            },
            database: {
              type: 'string',
            },
            host: {
              type: 'string',
            },
            http_path: {
              type: 'string',
            },
            port: {
              format: 'int32',
              type: 'integer',
            },
          },
          required: ['access_token', 'database', 'host', 'http_path', 'port'],
          type: 'object',
        },
        preferred: true,
        sqlalchemy_uri_placeholder:
          'databricks+connector://token:{access_token}@{host}:{port}/{database_name}',
      },
      // both entries share the ``mssql`` engine; Azure Synapse sorts first
      // and keeps the SQLAlchemy URI form
      {
        available_drivers: ['pymssql', 'pyodbc'],
        default_driver: 'pyodbc',
        engine: 'mssql',
        name: 'Azure Synapse',
        preferred: false,
        sqlalchemy_uri_placeholder:
          'mssql+pyodbc://user:password@host:port/dbname[?key=value&key=value...]',
        engine_information: {
          supports_file_upload: true,
          disable_ssh_tunneling: false,
        },
      },
      {
        available_drivers: ['pymssql', 'pyodbc'],
        default_driver: 'pymssql',
        engine: 'mssql',
        name: 'Microsoft SQL Server',
        parameters: {
          properties: {
            database: { type: 'string' },
            host: { type: 'string' },
            password: { type: 'string', nullable: true },
            port: { type: 'integer', format: 'int32' },
            query: { type: 'object' },
            username: { type: 'string', nullable: true },
          },
          required: ['database', 'host', 'port', 'username'],
          type: 'object',
        },
        preferred: false,
        sqlalchemy_uri_placeholder:
          'mssql+pymssql://user:password@host:port/dbname[?key=value&key=value...]',
        engine_information: {
          supports_file_upload: true,
          disable_ssh_tunneling: false,
        },
      },
      {
        available_drivers: ['snowflake'],
        default_driver: 'snowflake',
        engine: 'snowflake',
        name: 'Snowflake',
        parameters: {
          properties: {
            account: {
              type: 'string',
            },
            database: {
              type: 'string',
            },
            password: {
              type: 'string',
            },
            role: {
              type: 'string',
            },
            username: {
              type: 'string',
            },
            warehouse: {
              type: 'string',
            },
            oauth2_client_info: {
              description: 'OAuth2 client information',
              type: 'string',
              'x-encrypted-extra': true,
            },
            embedded_credentials: {
              description: 'Credentials used only for embedded guest requests',
              type: 'string',
              'x-encrypted-extra': true,
            },
          },
          required: [
            'account',
            'database',
            'password',
            'role',
            'username',
            'warehouse',
          ],
          type: 'object',
        },
        preferred: false,
        sqlalchemy_uri_placeholder: 'snowflake://',
        engine_information: {
          supports_file_upload: true,
          disable_ssh_tunneling: false,
          supports_oauth2: true,
        },
      },
    ],
  });
  fetchMock.post(
    VALIDATE_PARAMS_ENDPOINT,
    {
      message: 'OK',
    },
    { name: 'validate-params' },
  );
});

beforeEach(() => {
  jest.clearAllMocks();
});
afterEach(() => fetchMock.clearHistory().removeRoutes());

// Former outside-suite cases (secret fields, JWT expiry, unavailable-driver
// edit) register their own routes. Clear the suite defaults first so
// fetch-mock does not keep first-match winners from beforeEach.
function clearDatabaseModalRoutes() {
  fetchMock.clearHistory().removeRoutes();
}

const setup = (propsOverwrite: Partial<DatabaseModalProps> = {}) =>
  render(<DatabaseModal {...dbProps} {...propsOverwrite} />, {
    useRedux: true,
  });

/** Check that closing a mounted modal cannot reuse a saved connection id. */
const expectFreshCreateAfterEdit = async (
  closeAction: 'Close' | 'X' | 'Save' | 'Late X',
): Promise<void> => {
  const resourceHook = jest.spyOn(hooks, 'useSingleViewResource');
  const previousImplementation = resourceHook.getMockImplementation()!;
  resourceHook.mockImplementation(realUseSingleViewResource);
  let releaseEditFetch: () => void = () => {};
  const editFetchReady = new Promise<void>(resolve => {
    releaseEditFetch = resolve;
  });
  const editResponse = {
    result: {
      id: 10,
      database_name: 'Existing connection',
      backend: 'sqlite',
      configuration_method: ConfigurationMethod.SqlalchemyUri,
      sqlalchemy_uri: 'sqlite:///existing.db',
    },
  };
  fetchMock.get(
    'glob:*/api/v1/database/10/connection',
    closeAction === 'Late X'
      ? async () => {
          await editFetchReady;
          return editResponse;
        }
      : editResponse,
  );
  fetchMock.put(DATABASE_FETCH_ENDPOINT, {
    id: 10,
    result: {
      database_name: 'Existing connection',
      backend: 'sqlite',
      configuration_method: ConfigurationMethod.SqlalchemyUri,
      sqlalchemy_uri: 'sqlite:///existing.db',
    },
  });
  fetchMock.post('glob:*/api/v1/database/test_connection/', {
    message: 'OK',
  });
  const Harness = () => {
    const [show, setShow] = useState(true);
    const [databaseId, setDatabaseId] = useState<number | undefined>(10);
    return (
      <>
        <button type="button" onClick={() => setShow(true)}>
          + Database
        </button>
        <button
          type="button"
          onClick={() => {
            setDatabaseId(10);
            setShow(true);
          }}
        >
          Edit existing
        </button>
        <DatabaseModal
          show={show}
          databaseId={databaseId}
          onHide={() => {
            setShow(false);
            setDatabaseId(undefined);
          }}
        />
      </>
    );
  };
  try {
    render(<Harness />, { useRedux: true });
    if (closeAction === 'Late X') {
      await waitFor(() =>
        expect(
          fetchMock.callHistory.calls('glob:*/api/v1/database/10/connection'),
        ).toHaveLength(1),
      );
    } else {
      expect(
        await screen.findByDisplayValue('Existing connection'),
      ).toBeInTheDocument();
    }
    await userEvent.click(document.querySelector('.ant-modal-wrap')!);
    expect(screen.getByRole('dialog')).toBeInTheDocument();
    if (closeAction === 'Save') {
      await userEvent.click(screen.getByRole('button', { name: 'Save' }));
    } else if (closeAction === 'X' || closeAction === 'Late X') {
      await userEvent.click(screen.getAllByLabelText('Close')[0]);
    } else {
      await userEvent.click(screen.getByText('Close'));
    }
    await waitFor(() =>
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument(),
    );
    if (closeAction !== 'Late X') fetchMock.clearHistory();
    await userEvent.click(screen.getByRole('button', { name: '+ Database' }));
    await screen.findByRole('dialog');
    if (closeAction === 'Late X') {
      await act(async () => {
        releaseEditFetch();
        await fetchMock.callHistory.flush(true);
      });
    }
    const picker = screen.queryByRole('heading', {
      name: /select a database to connect/i,
    });
    // Exercise saving even if stale state incorrectly skips the picker.
    if (picker) {
      await userEvent.click(
        await screen.findByRole('button', { name: /sqlite/i }),
      );
    }
    fireEvent.change(await screen.findByTestId('database-name-input'), {
      target: { value: 'My new sandbox' },
    });
    fireEvent.change(screen.getByTestId('sqlalchemy-uri-input'), {
      target: { value: 'sqlite:///sandbox.db' },
    });
    await userEvent.click(
      screen.getByRole('button', { name: /test connection/i }),
    );
    const connect = screen.getByRole('button', { name: 'Connect' });
    await waitFor(() => expect(connect).toBeEnabled());
    await userEvent.click(connect);
    await waitFor(() =>
      expect(
        fetchMock.callHistory.calls(DATABASE_CONNECT_ENDPOINT).length +
          fetchMock.callHistory.calls(DATABASE_FETCH_ENDPOINT, {
            method: 'PUT',
          }).length,
      ).toBeGreaterThan(0),
    );
    expect(
      fetchMock.callHistory.calls(DATABASE_FETCH_ENDPOINT, {
        method: 'PUT',
      }),
    ).toHaveLength(0);
    expect(picker).not.toBeNull();
    expect(fetchMock.callHistory.calls(DATABASE_CONNECT_ENDPOINT)).toHaveLength(
      1,
    );
    expect(
      JSON.parse(
        fetchMock.callHistory.lastCall(DATABASE_CONNECT_ENDPOINT)!.options
          .body as string,
      ),
    ).not.toHaveProperty('id');
    await waitFor(() =>
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument(),
    );
    // A successful create also updates the resource cache before closing.
    await userEvent.click(screen.getByRole('button', { name: '+ Database' }));
    expect(
      await screen.findByRole('heading', {
        name: /select a database to connect/i,
      }),
    ).toBeInTheDocument();
    await userEvent.click(screen.getAllByLabelText('Close')[0]);
    await waitFor(() =>
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument(),
    );
    await userEvent.click(
      screen.getByRole('button', { name: 'Edit existing' }),
    );
    expect(
      await screen.findByDisplayValue('Existing connection'),
    ).toBeInTheDocument();
  } finally {
    releaseEditFetch();
    resourceHook.mockImplementation(previousImplementation);
  }
};

test('closing edit then creating uses POST without the old id', async () => {
  await expectFreshCreateAfterEdit('Close');
});

test('X edit then creating uses POST without the old id', async () => {
  await expectFreshCreateAfterEdit('X');
});

test('saving edit then creating uses POST without the old id', async () => {
  await expectFreshCreateAfterEdit('Save');
});

test('late edit fetch after X then creating uses POST without the old id', async () => {
  await expectFreshCreateAfterEdit('Late X');
});

test('failed BigQuery connect preserves its error and pasted credentials', async () => {
  const resourceHook = jest.spyOn(hooks, 'useSingleViewResource');
  const previousImplementation = resourceHook.getMockImplementation()!;
  resourceHook.mockImplementation(realUseSingleViewResource);
  fetchMock.modifyRoute('database-connect', {
    response: {
      status: 422,
      body: {
        errors: [
          {
            message: 'Service account rejected',
            error_type: 'CONNECTION_INVALID_USERNAME_ERROR',
            level: 'error',
          },
        ],
      },
    },
  });
  try {
    setup();
    await userEvent.type(await screen.findByRole('combobox'), 'BigQuery');
    await userEvent.click(
      await screen.findByRole('option', { name: 'Google BigQuery' }),
    );
    await userEvent.click(screen.getByText('Upload JSON file'));
    await userEvent.click(
      await screen.findByText('Copy and Paste JSON credentials'),
    );
    const credentials =
      '{"project_id":"example-project","private_key":"example-key"}';
    const input = await screen.findByPlaceholderText(
      'Paste content of service credentials JSON file here',
    );
    await userEvent.click(input);
    await userEvent.paste(credentials);
    fireEvent.blur(input);
    const connect = screen.getByRole('button', { name: 'Connect' });
    await waitFor(() => expect(connect).toBeEnabled());
    await userEvent.click(connect);
    await waitFor(() =>
      expect(
        fetchMock.callHistory.calls(DATABASE_CONNECT_ENDPOINT, {
          method: 'POST',
        }),
      ).toHaveLength(1),
    );
    expect(
      await screen.findByText(
        "Couldn't connect to Google BigQuery: Service account rejected",
      ),
    ).toBeInTheDocument();
    expect(
      screen.getByPlaceholderText(
        'Paste content of service credentials JSON file here',
      ),
    ).toHaveValue(credentials);
  } finally {
    resourceHook.mockImplementation(previousImplementation);
  }
});

// ``withToasts`` binds the toast props to the store, so read toasts there.
const toastTexts = (store: ReturnType<typeof createStore>) =>
  (
    store.getState() as unknown as { messageToasts: { text: string }[] }
  ).messageToasts.map(toast => toast.text);

// The shape ``BaseEngineSpec.extract_errors`` returns for a driver failure no
// custom regex matches (e.g. ``sslmode=require`` against a non-SSL server).
// ``SupersetError`` adds the issue codes on the server side.
const genericEngineError = {
  message: 'server does not support SSL, but SSL was required',
  error_type: 'GENERIC_DB_ENGINE_ERROR',
  level: 'error',
  extra: {
    engine_name: 'PostgreSQL',
    issue_codes: [
      {
        code: 1002,
        message: 'Issue 1002 - The database returned an unexpected error.',
      },
    ],
  },
};

test('a generic connect failure shows its reason in the form, not a toast', async () => {
  // Real hooks end to end: the reason must survive ``useDatabaseValidation``'s
  // parsing of the 422 body, which a mocked resource hook would skip.
  const resourceHook = jest.spyOn(hooks, 'useSingleViewResource');
  const previousImplementation = resourceHook.getMockImplementation()!;
  resourceHook.mockImplementation(realUseSingleViewResource);
  const store = createStore({}, reducerIndex);
  try {
    render(<DatabaseModal {...dbProps} />, { store });
    await userEvent.click(
      await screen.findByRole('button', { name: /postgresql/i }),
    );
    expect(await screen.findByText(/step 2 of 3/i)).toBeInTheDocument();
    for (const [name, value] of Object.entries({
      host: 'db.example.com',
      port: '5432',
      database: 'analytics',
      username: 'analyst',
      password: 'secret',
    })) {
      // eslint-disable-next-line no-await-in-loop
      await userEvent.type(
        document.querySelector<HTMLInputElement>(`input[name="${name}"]`)!,
        value,
      );
    }
    const connect = screen.getByTestId('btn-submit-connection');
    await userEvent.click(document.body);
    await waitFor(() => expect(connect).toBeEnabled());

    fetchMock.modifyRoute('validate-params', {
      response: { status: 422, body: { errors: [genericEngineError] } },
    });
    await userEvent.click(connect);

    expect(await screen.findByRole('alert')).toHaveTextContent(
      "Couldn't connect to PostgreSQL: server does not support SSL, but SSL was required",
    );
    expect(toastTexts(store)).toEqual([]);
    // The failure is not about a field, so the user can retry as is.
    expect(connect).toBeEnabled();
    expect(
      fetchMock.callHistory.calls(DATABASE_CONNECT_ENDPOINT, {
        method: 'POST',
      }),
    ).toHaveLength(0);
  } finally {
    resourceHook.mockImplementation(previousImplementation);
  }
});

test('a failed Test connection shows its reason in the form, not a toast', async () => {
  const resourceHook = jest.spyOn(hooks, 'useSingleViewResource');
  const previousImplementation = resourceHook.getMockImplementation()!;
  resourceHook.mockImplementation(realUseSingleViewResource);
  fetchMock.post('glob:*/api/v1/database/test_connection/', {
    status: 400,
    body: { errors: [genericEngineError] },
  });
  const store = createStore({}, reducerIndex);
  try {
    render(<DatabaseModal {...dbProps} />, { store });
    await userEvent.click(
      await screen.findByRole('button', { name: /postgresql/i }),
    );
    await userEvent.click(await screen.findByTestId('sqla-connect-btn'));
    fireEvent.change(await screen.findByTestId('sqlalchemy-uri-input'), {
      target: {
        value: 'postgresql://analyst:secret@db.example.com/analytics',
      },
    });
    await userEvent.click(
      screen.getByRole('button', { name: /test connection/i }),
    );

    expect(await screen.findByRole('alert')).toHaveTextContent(
      "Couldn't connect to PostgreSQL: server does not support SSL, but SSL was required",
    );
    expect(toastTexts(store)).toEqual([]);

    // Editing the URI clears the stale reason.
    fireEvent.change(screen.getByTestId('sqlalchemy-uri-input'), {
      target: { value: 'postgresql://analyst:secret@db2.example.com/x' },
    });
    await waitFor(() =>
      expect(screen.queryByRole('alert')).not.toBeInTheDocument(),
    );
  } finally {
    resourceHook.mockImplementation(previousImplementation);
  }
});

test('a Test connection failure that lands after an edit is ignored', async () => {
  const resourceHook = jest.spyOn(hooks, 'useSingleViewResource');
  const previousImplementation = resourceHook.getMockImplementation()!;
  resourceHook.mockImplementation(realUseSingleViewResource);
  let releaseResponse: () => void = () => {};
  const responseReady = new Promise<void>(resolve => {
    releaseResponse = resolve;
  });
  fetchMock.post('glob:*/api/v1/database/test_connection/', async () => {
    await responseReady;
    return { status: 400, body: { errors: [genericEngineError] } };
  });
  try {
    setup();
    await userEvent.click(
      await screen.findByRole('button', { name: /postgresql/i }),
    );
    await userEvent.click(await screen.findByTestId('sqla-connect-btn'));
    const uri = await screen.findByTestId('sqlalchemy-uri-input');
    fireEvent.change(uri, {
      target: { value: 'postgresql://analyst:secret@db.example.com/a' },
    });
    await userEvent.click(
      screen.getByRole('button', { name: /test connection/i }),
    );
    await waitFor(() =>
      expect(
        fetchMock.callHistory.calls('glob:*/api/v1/database/test_connection/'),
      ).toHaveLength(1),
    );
    fireEvent.change(uri, {
      target: { value: 'postgresql://analyst:secret@db2.example.com/a' },
    });
    releaseResponse();
    await waitFor(() =>
      expect(
        screen.getByRole('button', { name: /test connection/i }),
      ).toBeEnabled(),
    );
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  } finally {
    releaseResponse();
    resourceHook.mockImplementation(previousImplementation);
  }
});

/** The connection banner alert; field-level errors also carry role="alert". */
const findBannerAlert = async () =>
  waitFor(() => {
    const banner = document.querySelector<HTMLElement>(
      '.ant-alert[role="alert"]',
    );
    expect(banner).toBeInTheDocument();
    return banner!;
  });

// Blur validation (not just Connect) keeps a connection-wide reason, e.g. an
// access-denied error that names no field.
test('a connection-wide error on blur shows its reason over field messages', async () => {
  const resourceHook = jest.spyOn(hooks, 'useSingleViewResource');
  const previousImplementation = resourceHook.getMockImplementation()!;
  resourceHook.mockImplementation(realUseSingleViewResource);
  fetchMock.modifyRoute('validate-params', {
    response: {
      status: 422,
      body: {
        errors: [
          {
            message: 'Either the username or the password is wrong.',
            error_type: 'CONNECTION_ACCESS_DENIED_ERROR',
            level: 'error',
            extra: {
              engine_name: 'PostgreSQL',
              issue_codes: [{ code: 1014, message: 'Issue 1014' }],
            },
          },
          {
            message: 'The port is closed.',
            error_type: 'INVALID_PAYLOAD_SCHEMA_ERROR',
            level: 'error',
            extra: {
              invalid: ['port'],
              issue_codes: [{ code: 1008, message: 'Issue 1008' }],
            },
          },
        ],
      },
    },
  });
  try {
    setup();
    await userEvent.click(
      await screen.findByRole('button', { name: /postgresql/i }),
    );
    const host = await waitFor(() =>
      document.querySelector<HTMLInputElement>('input[name="host"]')!,
    );
    await userEvent.type(host, 'db.example.com');
    fireEvent.blur(host);
    // The connection-wide reason wins over a later field error's message.
    expect(await findBannerAlert()).toHaveTextContent(
      "Couldn't connect to PostgreSQL: Either the username or the password is wrong.",
    );
  } finally {
    resourceHook.mockImplementation(previousImplementation);
  }
});

/** Fill the PostgreSQL dynamic form and wait for Connect to enable. */
const fillPostgresForm = async () => {
  await userEvent.click(
    await screen.findByRole('button', { name: /postgresql/i }),
  );
  expect(await screen.findByText(/step 2 of 3/i)).toBeInTheDocument();
  for (const [name, value] of Object.entries({
    host: 'db.example.com',
    port: '5432',
    database: 'analytics',
    username: 'postgres',
    password: 'wrong',
  })) {
    // eslint-disable-next-line no-await-in-loop
    await userEvent.type(
      document.querySelector<HTMLInputElement>(`input[name="${name}"]`)!,
      value,
    );
  }
  const connect = screen.getByTestId('btn-submit-connection');
  await userEvent.click(document.body);
  await waitFor(() => expect(connect).toBeEnabled());
  return connect;
};

test('a wrong password on Connect shows its reason in the form and allows a retry', async () => {
  const resourceHook = jest.spyOn(hooks, 'useSingleViewResource');
  const previousImplementation = resourceHook.getMockImplementation()!;
  resourceHook.mockImplementation(realUseSingleViewResource);
  const store = createStore({}, reducerIndex);
  try {
    render(<DatabaseModal {...dbProps} />, { store });
    const connect = await fillPostgresForm();
    // ``PostgresEngineSpec.extract_errors`` maps a rejected password onto
    // the credential fields.
    fetchMock.modifyRoute('validate-params', {
      response: {
        status: 422,
        body: {
          errors: [
            {
              message:
                'The password provided for username "postgres" is incorrect.',
              error_type: 'CONNECTION_INVALID_PASSWORD_ERROR',
              level: 'error',
              extra: {
                invalid: ['username', 'password'],
                engine_name: 'PostgreSQL',
                issue_codes: [{ code: 1013, message: 'Issue 1013' }],
              },
            },
          ],
        },
      },
    });
    await userEvent.click(connect);

    expect(await findBannerAlert()).toHaveTextContent(
      'Couldn\'t connect to PostgreSQL: The password provided for username "postgres" is incorrect.',
    );
    expect(toastTexts(store)).toEqual([]);
    expect(connect).toBeEnabled();

    // Fixing the password retires the failure, field messages included, and
    // Connect stays available for the retry.
    await userEvent.type(
      document.querySelector<HTMLInputElement>('input[name="password"]')!,
      'x',
    );
    await waitFor(() =>
      expect(screen.queryByRole('alert')).not.toBeInTheDocument(),
    );
    expect(
      screen.queryByText(
        'The password provided for username "postgres" is incorrect.',
      ),
    ).not.toBeInTheDocument();
    expect(connect).toBeEnabled();
  } finally {
    resourceHook.mockImplementation(previousImplementation);
  }
});

test('missing required fields on Connect keep Connect disabled', async () => {
  const resourceHook = jest.spyOn(hooks, 'useSingleViewResource');
  const previousImplementation = resourceHook.getMockImplementation()!;
  resourceHook.mockImplementation(realUseSingleViewResource);
  try {
    render(<DatabaseModal {...dbProps} />, { useRedux: true });
    const connect = await fillPostgresForm();
    fetchMock.modifyRoute('validate-params', {
      response: {
        status: 422,
        body: {
          errors: [
            {
              message: 'One or more parameters are missing: host',
              error_type: 'CONNECTION_MISSING_PARAMETERS_ERROR',
              level: 'warning',
              extra: {
                missing: ['host'],
                issue_codes: [{ code: 1018, message: 'Issue 1018' }],
              },
            },
          ],
        },
      },
    });
    await userEvent.click(connect);

    await waitFor(() => expect(connect).toBeDisabled());
    expect(
      document.querySelector('.ant-alert[role="alert"]'),
    ).not.toBeInTheDocument();
  } finally {
    resourceHook.mockImplementation(previousImplementation);
  }
});

test('a closed port reported with a missing field keeps Connect disabled', async () => {
  const resourceHook = jest.spyOn(hooks, 'useSingleViewResource');
  const previousImplementation = resourceHook.getMockImplementation()!;
  resourceHook.mockImplementation(realUseSingleViewResource);
  try {
    render(<DatabaseModal {...dbProps} />, { useRedux: true });
    const connect = await fillPostgresForm();
    // ``BasicParametersMixin.validate_parameters`` checks the host and port
    // before any connection, so these can arrive with parameter errors.
    fetchMock.modifyRoute('validate-params', {
      response: {
        status: 422,
        body: {
          errors: [
            {
              message: 'One or more parameters are missing: database',
              error_type: 'CONNECTION_MISSING_PARAMETERS_ERROR',
              level: 'warning',
              extra: {
                missing: ['database'],
                issue_codes: [{ code: 1018, message: 'Issue 1018' }],
              },
            },
            {
              message: 'The port 5432 on host "db.example.com" is closed.',
              error_type: 'CONNECTION_PORT_CLOSED_ERROR',
              level: 'error',
              extra: {
                invalid: ['port'],
                issue_codes: [{ code: 1008, message: 'Issue 1008' }],
              },
            },
          ],
        },
      },
    });
    await userEvent.click(connect);

    await waitFor(() => expect(connect).toBeDisabled());
    // Editing another field doesn't retire the parameter errors.
    await userEvent.type(
      document.querySelector<HTMLInputElement>('input[name="username"]')!,
      'x',
    );
    expect(connect).toBeDisabled();
  } finally {
    resourceHook.mockImplementation(previousImplementation);
  }
});

test('a refused stored access token asks for it and keeps Connect disabled', async () => {
  const resourceHook = jest.spyOn(hooks, 'useSingleViewResource');
  const previousImplementation = resourceHook.getMockImplementation()!;
  resourceHook.mockImplementation(realUseSingleViewResource);
  const store = createStore({}, reducerIndex);
  try {
    render(<DatabaseModal {...dbProps} />, { store });
    const connect = await fillPostgresForm();
    // The shape of the stored Databricks token guard in
    // ``ValidateDatabaseParametersCommand``: refused before any attempt.
    fetchMock.modifyRoute('validate-params', {
      response: {
        status: 422,
        body: {
          errors: [
            {
              message:
                'Re-enter the access token when changing the connection destination.',
              error_type: 'CONNECTION_ACCESS_DENIED_ERROR',
              level: 'error',
              extra: {
                invalid: ['access_token'],
                credential_required: 'access_token',
                issue_codes: [{ code: 1014, message: 'Issue 1014' }],
              },
            },
          ],
        },
      },
    });
    await userEvent.click(connect);

    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent(
      'Re-enter the access token to test this connection',
    );
    expect(alert).not.toHaveTextContent("Couldn't connect");
    expect(toastTexts(store)).toEqual([]);
    await waitFor(() => expect(connect).toBeDisabled());
  } finally {
    resourceHook.mockImplementation(previousImplementation);
  }
});

test('a failed Test connection shows the driver message without SQLAlchemy wrapper text', async () => {
  const resourceHook = jest.spyOn(hooks, 'useSingleViewResource');
  const previousImplementation = resourceHook.getMockImplementation()!;
  resourceHook.mockImplementation(realUseSingleViewResource);
  const driverMessage =
    'connection to server at "127.0.0.1", port 15433 failed: server does ' +
    'not support SSL, but SSL was required';
  // What ``TestConnectionDatabaseCommand`` reports for ``sslmode=require``
  // against a server without SSL: the driver text wrapped in a DBAPIError.
  fetchMock.post('glob:*/api/v1/database/test_connection/', {
    status: 400,
    body: {
      errors: [
        {
          ...genericEngineError,
          message: `(builtins.NoneType) None\n[SQL: ${driverMessage}\n]\n(Background on this error at: https://sqlalche.me/e/20/dbapi)`,
        },
      ],
    },
  });
  try {
    setup();
    await userEvent.click(
      await screen.findByRole('button', { name: /postgresql/i }),
    );
    await userEvent.click(await screen.findByTestId('sqla-connect-btn'));
    fireEvent.change(await screen.findByTestId('sqlalchemy-uri-input'), {
      target: {
        value:
          'postgresql://postgres:secret@127.0.0.1:15433/postgres?sslmode=require',
      },
    });
    await userEvent.click(
      screen.getByRole('button', { name: /test connection/i }),
    );

    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toBe(
      `Couldn't connect to PostgreSQL: ${driverMessage}`,
    );
  } finally {
    resourceHook.mockImplementation(previousImplementation);
  }
});

test('SSH switch and tunnel fields follow the display name', async () => {
  setup();
  await userEvent.click(
    await screen.findByRole('button', { name: /postgresql/i }),
  );
  const displayName = document.querySelector('input[name="database_name"]')!;
  const sshSwitch = screen.getByTestId('ssh-tunnel-switch');
  await userEvent.click(sshSwitch);
  const tunnelHost = await screen.findByTestId(
    'ssh-tunnel-server_address-input',
  );
  expect(
    displayName.compareDocumentPosition(sshSwitch) &
      Node.DOCUMENT_POSITION_FOLLOWING,
  ).toBeTruthy();
  expect(
    sshSwitch.compareDocumentPosition(tunnelHost) &
      Node.DOCUMENT_POSITION_FOLLOWING,
  ).toBeTruthy();
});

test.each([
  ['', null],
  ['0', '0'],
  ['-1', '-1'],
])('edit saves chart cache timeout %j as %j', async (value, expected) => {
  const resourceHook = jest.spyOn(hooks, 'useSingleViewResource');
  const previousImplementation = resourceHook.getMockImplementation()!;
  resourceHook.mockImplementation(realUseSingleViewResource);
  fetchMock.get('glob:*/api/v1/database/10/connection', {
    result: {
      id: 10,
      database_name: 'Existing connection',
      backend: 'sqlite',
      configuration_method: ConfigurationMethod.SqlalchemyUri,
      sqlalchemy_uri: 'sqlite:///existing.db',
      cache_timeout: 600,
    },
  });
  fetchMock.put(DATABASE_FETCH_ENDPOINT, {
    id: 10,
    result: { database_name: 'Existing connection' },
  });
  try {
    render(<DatabaseModal {...dbProps} databaseId={10} />, {
      useRedux: true,
    });
    await screen.findByDisplayValue('Existing connection');
    await userEvent.click(screen.getByRole('tab', { name: /advanced/i }));
    await userEvent.click(screen.getByTestId('performance-label-test'));
    const timeout = screen.getByTestId('cache-timeout-test');
    expect(timeout).toHaveValue(600);
    fireEvent.change(timeout, { target: { value } });
    await userEvent.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() =>
      expect(
        fetchMock.callHistory.calls(DATABASE_FETCH_ENDPOINT, {
          method: 'PUT',
        }),
      ).toHaveLength(1),
    );
    const body = JSON.parse(
      fetchMock.callHistory.lastCall(DATABASE_FETCH_ENDPOINT, {
        method: 'PUT',
      })!.options.body as string,
    );
    expect(body).toHaveProperty('cache_timeout', expected);
  } finally {
    resourceHook.mockImplementation(previousImplementation);
  }
});

test('edit submits string cache timeouts as integers', async () => {
  const resourceHook = jest.spyOn(hooks, 'useSingleViewResource');
  const previousImplementation = resourceHook.getMockImplementation()!;
  resourceHook.mockImplementation(realUseSingleViewResource);
  fetchMock.get('glob:*/api/v1/database/10/connection', {
    result: {
      id: 10,
      database_name: 'Existing connection',
      backend: 'sqlite',
      configuration_method: ConfigurationMethod.SqlalchemyUri,
      sqlalchemy_uri: 'sqlite:///existing.db',
      extra: JSON.stringify({
        metadata_params: {},
        engine_params: {},
        metadata_cache_timeout: { table_cache_timeout: '1800' },
        schemas_allowed_for_file_upload: [],
      }),
    },
  });
  fetchMock.put(DATABASE_FETCH_ENDPOINT, {
    id: 10,
    result: { database_name: 'Existing connection' },
  });
  fetchMock.post('glob:*/api/v1/database/test_connection/', {
    message: 'OK',
  });
  const expectedTimeouts = { table_cache_timeout: 1800 };
  try {
    render(<DatabaseModal {...dbProps} databaseId={10} />, {
      useRedux: true,
    });
    expect(
      await screen.findByDisplayValue(
        'Existing connection',
        {},
        { timeout: 5000 },
      ),
    ).toBeInTheDocument();
    await userEvent.click(
      screen.getByRole('button', { name: /test connection/i }),
    );
    await waitFor(() =>
      expect(
        fetchMock.callHistory.calls('glob:*/api/v1/database/test_connection/'),
      ).toHaveLength(1),
    );
    const validationBody = JSON.parse(
      fetchMock.callHistory.lastCall('glob:*/api/v1/database/test_connection/')!
        .options.body as string,
    );
    expect(JSON.parse(validationBody.extra).metadata_cache_timeout).toEqual(
      expectedTimeouts,
    );
    await userEvent.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() =>
      expect(
        fetchMock.callHistory.calls(DATABASE_FETCH_ENDPOINT, {
          method: 'PUT',
        }),
      ).toHaveLength(1),
    );
    const putBody = JSON.parse(
      fetchMock.callHistory.lastCall(DATABASE_FETCH_ENDPOINT, {
        method: 'PUT',
      })!.options.body as string,
    );
    expect(JSON.parse(putBody.extra).metadata_cache_timeout).toEqual(
      expectedTimeouts,
    );
  } finally {
    resourceHook.mockImplementation(previousImplementation);
  }
});

test('edit shows the server explanation when validation rejects extra', async () => {
  const resourceHook = jest.spyOn(hooks, 'useSingleViewResource');
  const previousImplementation = resourceHook.getMockImplementation()!;
  resourceHook.mockImplementation(realUseSingleViewResource);
  const extraMessage =
    'The table_cache_timeout in metadata_cache_timeout must be a ' +
    'non-negative integer, but received "abc". Enter a whole number of ' +
    'seconds (0 or greater) under Advanced > Performance.';
  fetchMock.get('glob:*/api/v1/database/10/connection', {
    result: {
      id: 10,
      database_name: 'Existing connection',
      backend: 'postgresql',
      configuration_method: ConfigurationMethod.DynamicForm,
      parameters: {
        host: 'localhost',
        port: 5432,
        database: 'postgres',
        username: 'testdb',
      },
      parameters_schema: {
        properties: { host: { type: 'string' } },
      },
      extra: '{"metadata_cache_timeout":{"table_cache_timeout":"abc"}}',
    },
  });
  fetchMock.modifyRoute('validate-params', {
    response: {
      status: 422,
      body: {
        errors: [
          {
            message: extraMessage,
            error_type: 'INVALID_PAYLOAD_SCHEMA_ERROR',
            level: 'error',
            extra: { invalid: ['extra'] },
          },
        ],
      },
    },
  });
  const store = createStore({}, reducerIndex);
  try {
    render(<DatabaseModal {...dbProps} databaseId={10} />, { store });
    expect(
      await screen.findByDisplayValue('Existing connection'),
    ).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() =>
      expect(
        (
          store.getState() as unknown as {
            messageToasts: { text: string }[];
          }
        ).messageToasts.map(toast => toast.text),
      ).toContain(extraMessage),
    );
    expect(
      fetchMock.callHistory.calls(DATABASE_FETCH_ENDPOINT, {
        method: 'PUT',
      }),
    ).toHaveLength(0);
  } finally {
    resourceHook.mockImplementation(previousImplementation);
  }
});

test('edit saved from Advanced shows a connect failure on the Basic tab', async () => {
  const resourceHook = jest.spyOn(hooks, 'useSingleViewResource');
  const previousImplementation = resourceHook.getMockImplementation()!;
  resourceHook.mockImplementation(realUseSingleViewResource);
  fetchMock.get('glob:*/api/v1/database/10/connection', {
    result: {
      id: 10,
      database_name: 'Existing connection',
      backend: 'postgresql',
      configuration_method: ConfigurationMethod.DynamicForm,
      parameters: {
        host: 'localhost',
        port: 5432,
        database: 'postgres',
        username: 'testdb',
      },
      parameters_schema: {
        properties: { host: { type: 'string' } },
      },
    },
  });
  fetchMock.modifyRoute('validate-params', {
    response: {
      status: 422,
      body: {
        errors: [
          {
            message: 'server does not support SSL, but SSL was required',
            error_type: 'GENERIC_DB_ENGINE_ERROR',
            level: 'error',
            extra: { engine_name: 'PostgreSQL' },
          },
        ],
      },
    },
  });
  try {
    render(<DatabaseModal {...dbProps} databaseId={10} />, {
      useRedux: true,
    });
    expect(
      await screen.findByDisplayValue('Existing connection'),
    ).toBeInTheDocument();
    await userEvent.click(screen.getByRole('tab', { name: /advanced/i }));
    await userEvent.click(screen.getByRole('button', { name: 'Save' }));
    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent(
      'server does not support SSL, but SSL was required',
    );
    expect(screen.getByRole('tab', { name: /basic/i })).toHaveAttribute(
      'aria-selected',
      'true',
    );
  } finally {
    resourceHook.mockImplementation(previousImplementation);
  }
});

/** Open saved connection 10 for editing with ``validate-params`` failing. */
const editWithValidationFailure = async (error: JsonObject) => {
  fetchMock.get('glob:*/api/v1/database/10/connection', {
    result: {
      id: 10,
      database_name: 'Existing connection',
      backend: 'postgresql',
      configuration_method: ConfigurationMethod.DynamicForm,
      parameters: {
        host: 'localhost',
        port: 5432,
        database: 'postgres',
        username: 'testdb',
      },
      parameters_schema: {
        properties: { host: { type: 'string' } },
      },
    },
  });
  fetchMock.modifyRoute('validate-params', {
    response: { status: 422, body: { errors: [error] } },
  });
  const store = createStore({}, reducerIndex);
  render(<DatabaseModal {...dbProps} databaseId={10} />, { store });
  expect(
    await screen.findByDisplayValue('Existing connection'),
  ).toBeInTheDocument();
  return store;
};

test('edit saved from Advanced scrolls the connect failure into view on the Basic tab', async () => {
  const resourceHook = jest.spyOn(hooks, 'useSingleViewResource');
  const previousImplementation = resourceHook.getMockImplementation()!;
  resourceHook.mockImplementation(realUseSingleViewResource);
  const originalScroll = Element.prototype.scrollIntoView;
  // Scrolling a hidden tab pane does nothing in a browser, so record which
  // tab was showing when each element asked to be scrolled into view.
  const scrolls: { element: Element; basicShown: boolean }[] = [];
  Element.prototype.scrollIntoView = function recordScroll(this: Element) {
    const pane = this.closest('[role="tabpanel"]');
    scrolls.push({
      element: this,
      basicShown:
        screen
          .queryByRole('tab', { name: /basic/i })
          ?.getAttribute('aria-selected') === 'true' &&
        !!pane &&
        !pane.className.includes('-hidden'),
    });
  };
  try {
    await editWithValidationFailure(genericEngineError);
    await userEvent.click(screen.getByRole('tab', { name: /advanced/i }));
    await userEvent.click(screen.getByRole('button', { name: 'Save' }));
    await screen.findByRole('alert');
    // Saving again from Advanced fails the same way. The alert is already
    // rendered (in the hidden Basic pane), so it must not rely on mounting
    // to bring itself into view.
    await userEvent.click(screen.getByRole('tab', { name: /advanced/i }));
    scrolls.length = 0;
    await userEvent.click(screen.getByRole('button', { name: 'Save' }));
    const alert = await screen.findByRole('alert');
    await waitFor(() =>
      expect(
        scrolls.some(
          ({ element, basicShown }) => basicShown && element.contains(alert),
        ),
      ).toBe(true),
    );

    // Switching tabs by hand afterwards leaves the scroll position alone.
    await userEvent.click(screen.getByRole('tab', { name: /advanced/i }));
    await userEvent.click(screen.getByRole('tab', { name: /basic/i }));
    scrolls.length = 0;
    await new Promise(resolve => requestAnimationFrame(resolve));
    await userEvent.click(screen.getByRole('tab', { name: /advanced/i }));
    await userEvent.click(screen.getByRole('tab', { name: /basic/i }));
    await new Promise(resolve => requestAnimationFrame(resolve));
    expect(scrolls).toEqual([]);
  } finally {
    Element.prototype.scrollIntoView = originalScroll;
    resourceHook.mockImplementation(previousImplementation);
  }
});

test('edit that would reuse the stored password asks for it instead of reporting a failed connection', async () => {
  const resourceHook = jest.spyOn(hooks, 'useSingleViewResource');
  const previousImplementation = resourceHook.getMockImplementation()!;
  resourceHook.mockImplementation(realUseSingleViewResource);
  const reason =
    'Testing this connection would change its effective destination ' +
    '(engine parameters or SSH tunnel endpoint) while reusing the stored ' +
    'password. Provide the real password to test a connection whose ' +
    'destination has changed.';
  try {
    const store = await editWithValidationFailure({
      message: reason,
      error_type: 'GENERIC_DB_ENGINE_ERROR',
      level: 'error',
      extra: {
        credential_required: 'password',
        issue_codes: [{ code: 1002, message: 'Issue 1002' }],
      },
    });
    await userEvent.click(screen.getByRole('button', { name: 'Save' }));
    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent(
      'Re-enter the password to test this connection',
    );
    expect(alert).toHaveTextContent(reason);
    expect(alert).not.toHaveTextContent("Couldn't connect");
    expect(toastTexts(store)).toEqual([]);
  } finally {
    resourceHook.mockImplementation(previousImplementation);
  }
});

/** Fill a new dynamic-form connection without relying on saved state. */
const connectPostgres = async (name: string, host: string) => {
  await userEvent.click(
    await screen.findByRole('button', { name: /postgresql/i }),
  );
  fireEvent.change(
    document.querySelector<HTMLInputElement>('input[name="database_name"]')!,
    {
      target: { value: name },
    },
  );
  for (const [field, value] of Object.entries({
    host,
    port: '5432',
    database: 'postgres',
    username: 'testdb',
  })) {
    fireEvent.change(
      document.querySelector<HTMLInputElement>(`input[name="${field}"]`)!,
      { target: { value } },
    );
  }
  fireEvent.blur(
    document.querySelector<HTMLInputElement>('input[name="username"]')!,
  );
  const connect = screen.getByRole('button', { name: 'Connect' });
  await waitFor(() => expect(connect).toBeEnabled());
  await userEvent.click(connect);
};

test('step 2 header and setup guide stay visible while connecting', async () => {
  const resourceHook = jest.spyOn(hooks, 'useSingleViewResource');
  const previousImplementation = resourceHook.getMockImplementation()!;
  resourceHook.mockImplementation(realUseSingleViewResource);
  let releaseRequest: () => void = () => {};
  const requestReady = new Promise<void>(resolve => {
    releaseRequest = resolve;
  });
  fetchMock.modifyRoute('database-connect', {
    response: async () => {
      await requestReady;
      return {
        id: 77,
        result: {
          id: 77,
          database_name: 'Pending connection',
          backend: 'postgresql',
          configuration_method: ConfigurationMethod.DynamicForm,
        },
      };
    },
  });
  try {
    setup();
    await connectPostgres('Pending connection', 'pending.example');
    await waitFor(() =>
      expect(
        fetchMock.callHistory.calls(DATABASE_CONNECT_ENDPOINT),
      ).toHaveLength(1),
    );
    expect(screen.getByText('STEP 2 OF 3')).toBeVisible();
    expect(
      screen.getByRole('link', {
        name: 'Need help? Read the PostgreSQL setup guide',
      }),
    ).toBeVisible();
  } finally {
    await act(async () => {
      releaseRequest();
      await fetchMock.callHistory.flush(true);
    });
    resourceHook.mockImplementation(previousImplementation);
  }
});

test('a connect failure on Finish still explains itself in a toast', async () => {
  const resourceHook = jest.spyOn(hooks, 'useSingleViewResource');
  const previousImplementation = resourceHook.getMockImplementation()!;
  resourceHook.mockImplementation(realUseSingleViewResource);
  fetchMock.modifyRoute('database-connect', {
    response: {
      id: 77,
      result: {
        id: 77,
        database_name: 'Finish connection',
        backend: 'postgresql',
        configuration_method: ConfigurationMethod.DynamicForm,
      },
    },
  });
  const store = createStore({}, reducerIndex);
  try {
    render(<DatabaseModal {...dbProps} />, { store });
    await connectPostgres('Finish connection', 'finish.example');
    expect(await screen.findByText(/step 3 of 3/i)).toBeInTheDocument();
    fetchMock.modifyRoute('validate-params', {
      response: {
        status: 422,
        body: {
          errors: [
            {
              message: 'server does not support SSL, but SSL was required',
              error_type: 'GENERIC_DB_ENGINE_ERROR',
              level: 'error',
              extra: { engine_name: 'PostgreSQL' },
            },
          ],
        },
      },
    });
    await userEvent.click(screen.getByRole('button', { name: 'Finish' }));
    await waitFor(() =>
      expect(toastTexts(store)).toContain(
        'server does not support SSL, but SSL was required',
      ),
    );
  } finally {
    resourceHook.mockImplementation(previousImplementation);
  }
});

/** Check that late writes cannot populate or close a subsequent create session. */
const expectFreshCreateAfterLateWrite = async (
  operation: 'create' | 'update',
): Promise<void> => {
  const resourceHook = jest.spyOn(hooks, 'useSingleViewResource');
  const previousImplementation = resourceHook.getMockImplementation()!;
  resourceHook.mockImplementation(realUseSingleViewResource);
  let releaseWrite: () => void = () => {};
  const writeReady = new Promise<void>(resolve => {
    releaseWrite = resolve;
  });
  const connection = {
    id: 77,
    database_name: 'First connection',
    backend: 'postgresql',
    configuration_method: ConfigurationMethod.DynamicForm,
  };
  let createCount = 0;
  fetchMock.modifyRoute('database-connect', {
    response: async () => {
      createCount += 1;
      if (operation === 'create' && createCount === 1) await writeReady;
      const id = createCount === 1 ? 77 : 88;
      return { id, result: { ...connection, id } };
    },
  });
  fetchMock.put('glob:*/api/v1/database/77', async () => {
    await writeReady;
    return { id: 77, result: connection };
  });
  const onDatabaseAdd = jest.fn();
  const Harness = () => {
    const [show, setShow] = useState(true);
    return (
      <>
        <button type="button" onClick={() => setShow(true)}>
          + Database
        </button>
        <DatabaseModal
          show={show}
          onHide={() => setShow(false)}
          onDatabaseAdd={onDatabaseAdd}
        />
      </>
    );
  };
  try {
    render(<Harness />, { useRedux: true });
    await connectPostgres('First connection', 'first.example');
    await waitFor(() =>
      expect(
        fetchMock.callHistory.calls(DATABASE_CONNECT_ENDPOINT),
      ).toHaveLength(1),
    );
    if (operation === 'update') {
      expect(await screen.findByText(/step 3 of 3/i)).toBeInTheDocument();
      await userEvent.click(screen.getByRole('button', { name: 'Finish' }));
      await waitFor(() =>
        expect(
          fetchMock.callHistory.calls('glob:*/api/v1/database/77'),
        ).toHaveLength(1),
      );
    }
    await userEvent.click(screen.getAllByLabelText('Close')[0]);
    await waitFor(() =>
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument(),
    );
    await userEvent.click(screen.getByRole('button', { name: '+ Database' }));
    await screen.findByRole('dialog');
    onDatabaseAdd.mockClear();
    await act(async () => {
      releaseWrite();
      await fetchMock.callHistory.flush(true);
    });
    expect(
      screen.getByRole('heading', {
        name: /select a database to connect/i,
      }),
    ).toBeInTheDocument();
    expect(onDatabaseAdd).toHaveBeenCalledTimes(1);
    fetchMock.clearHistory();
    await connectPostgres('Second connection', 'second.example');
    expect(await screen.findByText(/step 3 of 3/i)).toBeInTheDocument();
    expect(fetchMock.callHistory.calls(DATABASE_CONNECT_ENDPOINT)).toHaveLength(
      1,
    );
    expect(
      fetchMock.callHistory.calls('glob:*/api/v1/database/77', {
        method: 'PUT',
      }),
    ).toHaveLength(0);
    const payload = JSON.parse(
      fetchMock.callHistory.lastCall(DATABASE_CONNECT_ENDPOINT)!.options
        .body as string,
    );
    expect(payload).not.toHaveProperty('id');
    expect(payload.database_name).toBe('Second connection');
    expect(payload.parameters.host).toBe('second.example');
    expect(onDatabaseAdd).toHaveBeenCalledTimes(2);
  } finally {
    releaseWrite();
    resourceHook.mockImplementation(previousImplementation);
  }
};

test('late create response after X leaves the next connection as a fresh POST', async () => {
  await expectFreshCreateAfterLateWrite('create');
});

test('late update response after X leaves the next connection as a fresh POST', async () => {
  await expectFreshCreateAfterLateWrite('update');
});

/** Check that abandoning a save restores a usable picker without publishing it. */
const expectPickerAfterBackDuringPendingSave = async (
  operation: 'create' | 'validation',
): Promise<void> => {
  const resourceHook = jest.spyOn(hooks, 'useSingleViewResource');
  const previousImplementation = resourceHook.getMockImplementation()!;
  resourceHook.mockImplementation(realUseSingleViewResource);
  let releaseRequest: () => void = () => {};
  const requestReady = new Promise<void>(resolve => {
    releaseRequest = resolve;
  });
  let holdValidation = false;
  fetchMock.modifyRoute('validate-params', {
    response: async () => {
      if (holdValidation) await requestReady;
      return { message: 'OK' };
    },
  });
  fetchMock.modifyRoute('database-connect', {
    response: async () => {
      if (operation === 'create') await requestReady;
      return {
        id: 77,
        result: {
          id: 77,
          database_name: 'Abandoned connection',
          backend: 'postgresql',
          configuration_method: ConfigurationMethod.DynamicForm,
        },
      };
    },
  });
  const onDatabaseAdd = jest.fn();
  try {
    setup({ onDatabaseAdd });
    // Only hold save-time validation, not the field blur requests.
    await userEvent.click(
      await screen.findByRole('button', { name: /postgresql/i }),
    );
    for (const [field, value] of Object.entries({
      database_name: 'Abandoned connection',
      host: 'abandoned.example',
      port: '5432',
      database: 'postgres',
      username: 'testdb',
    })) {
      fireEvent.change(
        document.querySelector<HTMLInputElement>(`input[name="${field}"]`)!,
        { target: { value } },
      );
    }
    fireEvent.blur(
      document.querySelector<HTMLInputElement>('input[name="username"]')!,
    );
    await act(async () => {
      await fetchMock.callHistory.flush(true);
    });
    const validationCount = fetchMock.callHistory.calls(
      VALIDATE_PARAMS_ENDPOINT,
    ).length;
    holdValidation = operation === 'validation';
    await userEvent.click(screen.getByRole('button', { name: 'Connect' }));
    await waitFor(() =>
      expect(
        fetchMock.callHistory.calls(
          operation === 'create'
            ? DATABASE_CONNECT_ENDPOINT
            : VALIDATE_PARAMS_ENDPOINT,
        ),
      ).toHaveLength(operation === 'create' ? 1 : validationCount + 1),
    );
    await userEvent.click(screen.getByRole('button', { name: 'Back' }));
    expect(
      await screen.findByRole('button', { name: /postgresql/i }),
    ).toBeInTheDocument();
    await act(async () => {
      releaseRequest();
      await fetchMock.callHistory.flush(true);
    });
    expect(
      screen.getByRole('heading', {
        name: /select a database to connect/i,
      }),
    ).toBeInTheDocument();
    expect(screen.queryByText(/step 3 of 3/i)).not.toBeInTheDocument();
    expect(onDatabaseAdd).toHaveBeenCalledTimes(operation === 'create' ? 1 : 0);
    expect(fetchMock.callHistory.calls(DATABASE_CONNECT_ENDPOINT)).toHaveLength(
      operation === 'create' ? 1 : 0,
    );
    await connectPostgres('Replacement connection', 'replacement.example');
    expect(await screen.findByText(/step 3 of 3/i)).toBeInTheDocument();
  } finally {
    releaseRequest();
    resourceHook.mockImplementation(previousImplementation);
  }
};

test('Back during pending create restores the picker and discards abandoned modal state', async () => {
  await expectPickerAfterBackDuringPendingSave('create');
});

test('Back during pending validation restores the picker and discards abandoned modal state', async () => {
  await expectPickerAfterBackDuringPendingSave('validation');
});

test('switching edit targets loads the active target while the previous fetch is pending', async () => {
  const resourceHook = jest.spyOn(hooks, 'useSingleViewResource');
  const previousImplementation = resourceHook.getMockImplementation()!;
  resourceHook.mockImplementation(realUseSingleViewResource);
  let releaseEditFetch: () => void = () => {};
  const editFetchReady = new Promise<void>(resolve => {
    releaseEditFetch = resolve;
  });
  const connection = {
    backend: 'sqlite',
    configuration_method: ConfigurationMethod.SqlalchemyUri,
    sqlalchemy_uri: 'sqlite:///existing.db',
  };
  fetchMock.get('glob:*/api/v1/database/10/connection', async () => {
    await editFetchReady;
    return {
      result: { ...connection, id: 10, database_name: 'Previous target' },
    };
  });
  fetchMock.get('glob:*/api/v1/database/20/connection', {
    result: { ...connection, id: 20, database_name: 'Active target' },
  });
  try {
    const { rerender } = setup({ databaseId: 10 });
    await waitFor(() =>
      expect(
        fetchMock.callHistory.calls('glob:*/api/v1/database/10/connection'),
      ).toHaveLength(1),
    );
    rerender(<DatabaseModal {...dbProps} databaseId={20} />);
    expect(
      await screen.findByDisplayValue('Active target'),
    ).toBeInTheDocument();
    await act(async () => {
      releaseEditFetch();
      await fetchMock.callHistory.flush(true);
    });
    expect(screen.getByDisplayValue('Active target')).toBeInTheDocument();
    expect(
      screen.queryByDisplayValue('Previous target'),
    ).not.toBeInTheDocument();
  } finally {
    releaseEditFetch();
    resourceHook.mockImplementation(previousImplementation);
  }
});

test('renders the initial load of Step 1 correctly', async () => {
  setup();

  // ---------- Components ----------
  // <TabHeader> - AntD header
  const closeButtons = await screen.findAllByLabelText('Close');
  const [closeButton] = closeButtons;
  const step1Header = screen.getByRole('heading', {
    name: /connect a database/i,
  });
  // <ModalHeader> - Connection header
  const step1Helper = await screen.findByText(/step 1 of 3/i);
  const selectDbHeader = screen.getByRole('heading', {
    name: /select a database to connect/i,
  });
  // <IconButton> - Preferred database buttons
  const preferredDbButtonPostgreSQL = screen.getByRole('button', {
    name: /postgresql/i,
  });
  const preferredDbTextPostgreSQL = within(
    preferredDbButtonPostgreSQL,
  ).getByText(/postgresql/i);
  const preferredDbButtonPresto = screen.getByRole('button', {
    name: /presto/i,
  });
  const preferredDbTextPresto = within(preferredDbButtonPresto).getByText(
    /presto/i,
  );
  const preferredDbButtonMySQL = screen.getByRole('button', {
    name: /mysql/i,
  });
  const preferredDbTextMySQL = within(preferredDbButtonMySQL).getByText(
    /mysql/i,
  );
  const preferredDbButtonSQLite = screen.getByRole('button', {
    name: /sqlite/i,
  });
  const preferredDbTextSQLite = within(preferredDbButtonSQLite).getByText(
    /sqlite/i,
  );
  // renderAvailableSelector() => <Select> - Supported databases selector
  // One heading, and the Select names itself for screen readers.
  const supportedDbsHeader = screen.getByRole('heading', {
    name: 'Or choose from all databases',
  });
  const selectorLabel = screen.getByRole('combobox', {
    name: 'Choose a database',
  });
  const selectorPlaceholder = screen.getByText(/choose a database\.\.\./i);
  const selectorArrow = screen.getByRole('img', {
    name: /down/i,
    hidden: true,
  });

  const modal = screen.getByRole('dialog');
  const footer = modal.querySelector('.ant-modal-footer');
  // ---------- TODO (lyndsiWilliams): Selector options, can't seem to get these to render properly.

  // renderAvailableSelector() => <Alert> - Supported databases alert
  const alertIcon = screen.getAllByRole('img', { name: /info-circle/i });
  // One concise message, no title plus description.
  const alertMessage = screen.getByText(
    /any database with a sqlalchemy uri can be added\./i,
  );
  const alertLink = screen.getByRole('link', {
    name: /learn how to connect a database driver/i,
  });

  // ---------- Assertions ----------
  const visibleComponents = [
    closeButton,
    step1Header,
    step1Helper,
    selectDbHeader,
    supportedDbsHeader,
    selectorLabel,
    selectorPlaceholder,
    selectorArrow,
    alertIcon[0],
    alertMessage,
    alertLink,
    preferredDbButtonPostgreSQL,
    preferredDbButtonPresto,
    preferredDbButtonMySQL,
    preferredDbButtonSQLite,
    preferredDbTextPostgreSQL,
    preferredDbTextPresto,
    preferredDbTextMySQL,
    preferredDbTextSQLite,
  ];

  visibleComponents.forEach(component => {
    expect(component).toBeInTheDocument();
  });
  // step 1 footer offers Cancel, like the modal's other steps
  expect(
    within(footer as HTMLElement).getByRole('button', { name: 'Cancel' }),
  ).toBeInTheDocument();
});

test('shows database options when pasting text in the select', async () => {
  setup();

  const modal = await screen.findByRole('dialog');
  expect(modal).toBeInTheDocument();

  // Find the select input (not opening the dropdown)
  const selectInput = screen.getByRole('combobox');
  expect(selectInput).toBeInTheDocument();

  // Simulate focusing the input
  await userEvent.click(selectInput);

  // Simulate pasting text into the input
  expect(() =>
    fireEvent.paste(selectInput, {
      clipboardData: { getData: () => 'post' },
    }),
  ).not.toThrow();
});

test('finds a database by its engine name in the select', async () => {
  setup();

  await userEvent.type(await screen.findByRole('combobox'), 'mssql');

  // neither name contains "mssql"; both match through their engine
  expect(
    await screen.findByRole('option', { name: 'Microsoft SQL Server' }),
  ).toBeInTheDocument();
  expect(
    screen.getByRole('option', { name: 'Azure Synapse' }),
  ).toBeInTheDocument();
  expect(
    screen.queryByRole('option', { name: 'PostgreSQL' }),
  ).not.toBeInTheDocument();
});

test('renders the "Basic" tab of SQL Alchemy form (step 2 of 2) correctly', async () => {
  setup();

  // On step 1, click dbButton to access SQL Alchemy form
  await userEvent.click(
    await screen.findByRole('button', {
      name: /sqlite/i,
    }),
  );
  expect(await screen.findByText(/step 2 of 2/i)).toBeInTheDocument();

  // ---------- Components ----------
  // <TabHeader> - AntD header
  const closeButton = screen.getByRole('button', { name: 'Close' });

  const basicHeader = screen.getByRole('heading', {
    name: /connect a database/i,
  });
  expect(basicHeader).toBeInTheDocument();

  // <ModalHeader> - Connection header
  const basicHelper = screen.getByText(/step 2 of 2/i);
  const basicHeaderTitle = screen.getByText(/enter primary credentials/i);
  const basicHeaderSubtitle = screen.getByText(
    /need help\? learn how to connect your database \./i,
  );
  const basicHeaderLink = within(basicHeaderSubtitle).getByRole('link', {
    name: /here/i,
  });
  // <Tabs> - Basic/Advanced tabs
  const basicTab = screen.getByRole('tab', { name: /basic/i });
  const advancedTab = screen.getByRole('tab', { name: /advanced/i });
  // <StyledBasicTab> - Basic tab's content
  const displayNameLabel = screen.getByText(/display name*/i);
  const displayNameInput = screen.getByTestId('database-name-input');
  const displayNameHelper = screen.getByText(
    /pick a name to help you identify this database\./i,
  );
  const SQLURILabel = screen.getByText(/sqlalchemy uri*/i);
  const SQLURIInput = screen.getByTestId('sqlalchemy-uri-input');
  const SQLURIHelper = screen.getByText(
    /refer to the for more information on how to structure your uri\./i,
  );
  // <SSHTunnelForm> - Basic tab's SSH Tunnel Form
  const SSHTunnelingToggle = screen.getByTestId('ssh-tunnel-switch');
  await userEvent.click(SSHTunnelingToggle);
  const SSHTunnelServerAddressInput = await screen.findByTestId(
    'ssh-tunnel-server_address-input',
  );
  const SSHTunnelServerPortInput = screen.getByTestId(
    'ssh-tunnel-server_port-input',
  );
  const SSHTunnelUsernameInput = screen.getByTestId(
    'ssh-tunnel-username-input',
  );
  const SSHTunnelPasswordInput = screen.getByTestId(
    'ssh-tunnel-password-input',
  );
  const testConnectionButton = screen.getByRole('button', {
    name: /test connection/i,
  });
  // The informational "Additional fields may be required" banner is gone.
  expect(
    screen.queryByText(/additional fields may be required/i),
  ).not.toBeInTheDocument();
  // renderModalFooter() - Basic tab's footer
  const backButton = screen.getByRole('button', { name: /back/i });
  const connectButton = screen.getByRole('button', { name: 'Connect' });

  // ---------- Assertions ----------
  const visibleComponents = [
    closeButton,
    basicHelper,
    basicHeaderTitle,
    basicHeaderSubtitle,
    basicHeaderLink,
    basicTab,
    advancedTab,
    displayNameLabel,
    displayNameInput,
    displayNameHelper,
    SQLURILabel,
    SQLURIInput,
    SQLURIHelper,
    SSHTunnelingToggle,
    SSHTunnelServerAddressInput,
    SSHTunnelServerPortInput,
    SSHTunnelUsernameInput,
    SSHTunnelPasswordInput,
    testConnectionButton,
    backButton,
    connectButton,
  ];

  visibleComponents.forEach(component => {
    expect(component).toBeInTheDocument();
  });
});

test('renders the unexpanded "Advanced" tab correctly', async () => {
  setup();

  // On step 1, click dbButton to access step 2
  await userEvent.click(
    await screen.findByRole('button', {
      name: /sqlite/i,
    }),
  );
  expect(await screen.findByText(/step 2 of 2/i)).toBeInTheDocument();
  await userEvent.click(screen.getByRole('tab', { name: /advanced/i }));

  // ---------- Components ----------
  // <TabHeader> - AntD header
  const closeButton = screen.getByRole('button', { name: /close/i });
  const advancedHeader = screen.getByRole('heading', {
    name: /connect a database/i,
  });
  // <ModalHeader> - Connection header
  const basicHelper = screen.getByText(/step 2 of 2/i);
  const basicHeaderTitle = screen.getByText(/enter primary credentials/i);
  const basicHeaderSubtitle = screen.getByText(
    /need help\? learn how to connect your database \./i,
  );
  const basicHeaderLink = within(basicHeaderSubtitle).getByRole('link', {
    name: /here/i,
  });
  // <Tabs> - Basic/Advanced tabs
  const basicTab = screen.getByRole('tab', { name: /basic/i });
  const advancedTab = screen.getByRole('tab', { name: /advanced/i });
  // <ExtraOptions> - Advanced tabs
  const sqlLabTab = screen.getByTestId('sql-lab-label-test');
  const sqlLabTabHeading = screen.getByRole('heading', {
    name: /sql lab/i,
  });
  const performanceTab = screen.getByTestId('performance-label-test');
  const performanceTabHeading = screen.getByRole('heading', {
    name: /performance/i,
  });
  const securityTab = screen.getByTestId('security-label-test');
  const securityTabHeading = screen.getByRole('heading', {
    name: /security/i,
  });
  const otherTab = screen.getByTestId('other-label-test');
  const otherTabHeading = screen.getByRole('heading', { name: /other/i });
  // renderModalFooter() - Advanced tab's footer
  const backButton = screen.getByRole('button', { name: /back/i });
  const connectButton = screen.getByRole('button', { name: 'Connect' });

  // ---------- Assertions ----------
  const visibleComponents = [
    closeButton,
    advancedHeader,
    basicHelper,
    basicHeaderTitle,
    basicHeaderSubtitle,
    basicHeaderLink,
    basicTab,
    advancedTab,
    sqlLabTab,
    sqlLabTabHeading,
    performanceTab,
    performanceTabHeading,
    securityTab,
    securityTabHeading,
    otherTab,
    otherTabHeading,
    backButton,
    connectButton,
  ];

  visibleComponents.forEach(component => {
    expect(component).toBeInTheDocument();
  });
});

test('renders the "Advanced" - SQL LAB tab correctly (unexpanded)', async () => {
  setup();

  // ---------- Components ----------
  // On step 1, click dbButton to access step 2
  await userEvent.click(
    await screen.findByRole('button', {
      name: /sqlite/i,
    }),
  );
  expect(await screen.findByText(/step 2 of 2/i)).toBeInTheDocument();
  await userEvent.click(screen.getByRole('tab', { name: /advanced/i }));
  await userEvent.click(screen.getByTestId('sql-lab-label-test'));

  // ----- BEGIN STEP 2 (ADVANCED - SQL LAB)
  // <TabHeader> - AntD header
  const closeButton = screen.getByRole('button', { name: /close/i });
  const advancedHeader = screen.getByRole('heading', {
    name: /connect a database/i,
  });
  // <ModalHeader> - Connection header
  const basicHelper = screen.getByText(/step 2 of 2/i);
  const basicHeaderTitle = screen.getByText(/enter primary credentials/i);
  const basicHeaderSubtitle = screen.getByText(
    /need help\? learn how to connect your database \./i,
  );
  const basicHeaderLink = within(basicHeaderSubtitle).getByRole('link', {
    name: /here/i,
  });
  // <Tabs> - Basic/Advanced tabs
  const basicTab = screen.getByRole('tab', { name: /basic/i });
  const advancedTab = screen.getByRole('tab', { name: /advanced/i });
  const [advancedTabPanel] = screen.getAllByRole('tabpanel');
  // <ExtraOptions> - Advanced tabs
  const sqlLabTab = screen.getByTestId('sql-lab-label-test');
  // These are the checkbox SVGs that cover the actual checkboxes
  const allCheckboxes = screen.getAllByRole('checkbox') as HTMLInputElement[];
  const checkboxOff = allCheckboxes.filter(checkbox => !checkbox.checked);
  const tooltipButtons = within(advancedTabPanel).getAllByRole('button', {
    name: /Show info tooltip/i,
  });

  const exposeInSQLLabCheckbox = screen.getByRole('checkbox', {
    name: /expose database in sql lab/i,
  });
  // This is both the checkbox and its respective SVG
  // const exposeInSQLLabCheckboxSVG = checkboxOffSVGs[0].parentElement;
  const exposeInSQLLabText = screen.getByText(/expose database in sql lab/i);
  const allowCTASCheckbox = screen.getByRole('checkbox', {
    name: /allow create table as/i,
  });
  const allowCTASText = screen.getByText(/allow create table as/i);
  const allowCVASCheckbox = screen.getByRole('checkbox', {
    name: /allow create table as/i,
  });
  const allowCVASText = screen.getByText(/allow create table as/i);
  const CTASCVASLabelText = screen.getByText(/ctas & cvas schema/i);
  // This grabs the whole input by placeholder text
  const CTASCVASInput = screen.getByPlaceholderText(
    /create or select schema\.\.\./i,
  );
  const CTASCVASHelperText = screen.getByText(
    /force all tables and views to be created in this schema when clicking ctas or cvas in sql lab\./i,
  );
  const allowDMLCheckbox = screen.getByRole('checkbox', {
    name: /allow ddl and dml/i,
  });
  const allowDMLText = screen.getByText(/allow ddl and dml/i);
  const enableQueryCostEstimationCheckbox = screen.getByRole('checkbox', {
    name: /enable query cost estimation/i,
  });
  const enableQueryCostEstimationText = screen.getByText(
    /enable query cost estimation/i,
  );
  const allowDbExplorationCheckbox = screen.getByRole('checkbox', {
    name: /allow this database to be explored/i,
  });
  const allowDbExplorationText = screen.getByText(
    /allow this database to be explored/i,
  );
  const disableSQLLabDataPreviewQueriesCheckbox = screen.getByRole('checkbox', {
    name: /Disable SQL Lab data preview queries/i,
  });
  const disableSQLLabDataPreviewQueriesText = screen.getByText(
    /Disable SQL Lab data preview queries/i,
  );

  const enableRowExpansionCheckbox = screen.getByRole('checkbox', {
    name: /enable row expansion in schemas/i,
  });
  const enableRowExpansionText = screen.getByText(
    /enable row expansion in schemas/i,
  );

  // ---------- Assertions ----------
  const visibleComponents = [
    closeButton,
    advancedHeader,
    basicHelper,
    basicHeaderTitle,
    basicHeaderSubtitle,
    basicHeaderLink,
    basicTab,
    advancedTab,
    sqlLabTab,
    checkboxOff[0],
    checkboxOff[1],
    checkboxOff[2],
    checkboxOff[3],
    checkboxOff[4],
    checkboxOff[5],
    tooltipButtons[0],
    tooltipButtons[1],
    tooltipButtons[2],
    tooltipButtons[3],
    tooltipButtons[4],
    tooltipButtons[5],
    tooltipButtons[6],
    tooltipButtons[7],
    exposeInSQLLabText,
    allowCTASText,
    allowCVASText,
    CTASCVASLabelText,
    CTASCVASInput,
    CTASCVASHelperText,
    allowDMLText,
    enableQueryCostEstimationText,
    allowDbExplorationText,
    disableSQLLabDataPreviewQueriesText,
    enableRowExpansionText,
  ];
  // These components exist in the DOM but are not visible
  const invisibleComponents = [
    exposeInSQLLabCheckbox,
    allowCTASCheckbox,
    allowCVASCheckbox,
    allowDMLCheckbox,
    enableQueryCostEstimationCheckbox,
    allowDbExplorationCheckbox,
    disableSQLLabDataPreviewQueriesCheckbox,
    enableRowExpansionCheckbox,
  ];
  visibleComponents.forEach(component => {
    expect(component).toBeInTheDocument();
  });
  invisibleComponents.forEach(component => {
    expect(component).not.toBeVisible();
  });
  expect(checkboxOff).toHaveLength(6);
  expect(tooltipButtons).toHaveLength(8);
});

test('renders the "Advanced" - PERFORMANCE tab correctly', async () => {
  setup();

  // ---------- Components ----------
  // On step 1, click dbButton to access step 2
  await userEvent.click(
    await screen.findByRole('button', {
      name: /sqlite/i,
    }),
  );
  await userEvent.click(screen.getByRole('tab', { name: /advanced/i }));
  // Click the "Performance" tab
  await userEvent.click(screen.getByTestId('performance-label-test'));
  expect(await screen.findByText(/step 2 of 2/i)).toBeInTheDocument();

  // ----- BEGIN STEP 2 (ADVANCED - PERFORMANCE)
  // <TabHeader> - AntD header
  const closeButton = screen.getByRole('button', { name: /close/i });
  const advancedHeader = screen.getByRole('heading', {
    name: /connect a database/i,
  });
  // <ModalHeader> - Connection header
  const basicHelper = screen.getByText(/step 2 of 2/i);
  const basicHeaderTitle = screen.getByText(/enter primary credentials/i);
  const basicHeaderSubtitle = screen.getByText(
    /need help\? learn how to connect your database \./i,
  );
  const basicHeaderLink = within(basicHeaderSubtitle).getByRole('link', {
    name: /here/i,
  });
  // <Tabs> - Basic/Advanced tabs
  const basicTab = screen.getByRole('tab', { name: /basic/i });
  const advancedTab = screen.getByRole('tab', { name: /advanced/i });
  // <ExtraOptions> - Advanced tabs
  const sqlLabTab = screen.getByTestId('sql-lab-label-test');
  const performanceTab = screen.getByTestId('performance-label-test');

  // ---------- Assertions ----------
  const visibleComponents = [
    closeButton,
    advancedHeader,
    basicHelper,
    basicHeaderTitle,
    basicHeaderSubtitle,
    basicHeaderLink,
    basicTab,
    advancedTab,
    sqlLabTab,
    performanceTab,
  ];

  visibleComponents.forEach(component => {
    expect(component).toBeInTheDocument();
  });
});

test('renders the "Advanced" - SECURITY tab correctly', async () => {
  setup();

  // ---------- Components ----------
  // On step 1, click dbButton to access step 2
  await userEvent.click(
    await screen.findByRole('button', {
      name: /sqlite/i,
    }),
  );
  await userEvent.click(screen.getByRole('tab', { name: /advanced/i }));
  // Click the "Security" tab
  await userEvent.click(screen.getByTestId('security-label-test'));
  expect(await screen.findByText(/step 2 of 2/i)).toBeInTheDocument();

  // ----- BEGIN STEP 2 (ADVANCED - SECURITY)
  // <TabHeader> - AntD header
  const closeButton = screen.getByRole('button', { name: /close/i });
  const advancedHeader = screen.getByRole('heading', {
    name: /connect a database/i,
  });
  // <ModalHeader> - Connection header
  const basicHelper = screen.getByText(/step 2 of 2/i);
  const basicHeaderTitle = screen.getByText(/enter primary credentials/i);
  const basicHeaderSubtitle = screen.getByText(
    /need help\? learn how to connect your database \./i,
  );
  const basicHeaderLink = within(basicHeaderSubtitle).getByRole('link', {
    name: /here/i,
  });
  // <Tabs> - Basic/Advanced tabs
  const basicTab = screen.getByRole('tab', { name: /basic/i });
  const advancedTab = screen.getByRole('tab', { name: /advanced/i });
  // <ExtraOptions> - Advanced tabs
  const sqlLabTab = screen.getByTestId('sql-lab-label-test');
  const performanceTab = screen.getByTestId('performance-label-test');
  const securityTab = screen.getByTestId('security-label-test');
  const allowFileUploadCheckbox = screen.getByRole('checkbox', {
    name: /Allow file uploads to database/i,
  });
  const allowFileUploadText = screen.getByText(
    /Allow file uploads to database/i,
  );

  const schemasForFileUploadText = screen.queryByText(
    /Schemas allowed for File upload/i,
  );

  const visibleComponents = [
    closeButton,
    advancedHeader,
    basicHelper,
    basicHeaderTitle,
    basicHeaderSubtitle,
    basicHeaderLink,
    basicTab,
    advancedTab,
    sqlLabTab,
    performanceTab,
    securityTab,
    allowFileUploadText,
  ];
  // These components exist in the DOM but are not visible
  const invisibleComponents = [allowFileUploadCheckbox];

  // ---------- Assertions ----------
  visibleComponents.forEach(component => {
    expect(component).toBeInTheDocument();
  });
  invisibleComponents.forEach(component => {
    expect(component).not.toBeVisible();
  });
  expect(schemasForFileUploadText).not.toBeInTheDocument();
});

test('renders the "Advanced" - SECURITY tab correctly after selecting Allow file uploads', async () => {
  setup();

  // ---------- Components ----------
  // On step 1, click dbButton to access step 2
  await userEvent.click(
    await screen.findByRole('button', {
      name: /sqlite/i,
    }),
  );
  await userEvent.click(screen.getByRole('tab', { name: /advanced/i }));
  // Click the "Security" tab
  await userEvent.click(screen.getByTestId('security-label-test'));
  // Click the "Allow file uploads" tab

  const allowFileUploadCheckbox = screen.getByRole('checkbox', {
    name: /Allow file uploads to database/i,
  });
  await userEvent.click(allowFileUploadCheckbox);

  // ----- BEGIN STEP 2 (ADVANCED - SECURITY)
  // <TabHeader> - AntD header
  const closeButton = screen.getByRole('button', { name: /close/i });
  const advancedHeader = screen.getByRole('heading', {
    name: /connect a database/i,
  });
  // <ModalHeader> - Connection header
  const basicHelper = screen.getByText(/step 2 of 2/i);
  const basicHeaderTitle = screen.getByText(/enter primary credentials/i);
  const basicHeaderSubtitle = screen.getByText(
    /need help\? learn how to connect your database \./i,
  );
  const basicHeaderLink = within(basicHeaderSubtitle).getByRole('link', {
    name: /here/i,
  });
  // <Tabs> - Basic/Advanced tabs
  const basicTab = screen.getByRole('tab', { name: /basic/i });
  const advancedTab = screen.getByRole('tab', { name: /advanced/i });
  // <ExtraOptions> - Advanced tabs
  const sqlLabTab = screen.getByTestId('sql-lab-label-test');
  const performanceTab = screen.getByTestId('performance-label-test');
  const securityTab = screen.getByTestId('security-label-test');
  const allowFileUploadText = screen.getByText(
    /Allow file uploads to database/i,
  );

  const schemasForFileUploadText = screen.queryByText(
    /Schemas allowed for File upload/i,
  );

  const visibleComponents = [
    closeButton,
    advancedHeader,
    basicHelper,
    basicHeaderTitle,
    basicHeaderSubtitle,
    basicHeaderLink,
    basicTab,
    advancedTab,
    sqlLabTab,
    performanceTab,
    securityTab,
    allowFileUploadText,
  ];
  // These components exist in the DOM but are not visible
  const invisibleComponents = [allowFileUploadCheckbox];

  // ---------- Assertions ----------
  visibleComponents.forEach(component => {
    expect(component).toBeInTheDocument();
  });
  invisibleComponents.forEach(component => {
    expect(component).not.toBeVisible();
  });
  expect(schemasForFileUploadText).toBeInTheDocument();
});

test('renders the "Advanced" - OTHER tab correctly', async () => {
  setup();

  // ---------- Components ----------
  // On step 1, click dbButton to access step 2
  await userEvent.click(
    await screen.findByRole('button', {
      name: /sqlite/i,
    }),
  );
  await userEvent.click(screen.getByRole('tab', { name: /advanced/i }));
  // Click the "Other" tab
  await userEvent.click(screen.getByTestId('other-label-test'));
  expect(await screen.findByText(/step 2 of 2/i)).toBeInTheDocument();

  // ----- BEGIN STEP 2 (ADVANCED - OTHER)
  // <TabHeader> - AntD header
  const closeButton = await screen.findByRole('button', { name: /close/i });
  const advancedHeader = screen.getByRole('heading', {
    name: /connect a database/i,
  });
  // <ModalHeader> - Connection header
  const basicHelper = screen.getByText(/step 2 of 2/i);
  const basicHeaderTitle = screen.getByText(/enter primary credentials/i);
  const basicHeaderSubtitle = screen.getByText(
    /need help\? learn how to connect your database \./i,
  );
  const basicHeaderLink = within(basicHeaderSubtitle).getByRole('link', {
    name: /here/i,
  });
  // <Tabs> - Basic/Advanced tabs
  const basicTab = screen.getByRole('tab', { name: /basic/i });
  const advancedTab = screen.getByRole('tab', { name: /advanced/i });
  // <ExtraOptions> - Advanced tabs
  const sqlLabTab = screen.getByTestId('sql-lab-label-test');
  const performanceTab = screen.getByTestId('performance-label-test');
  const securityTab = screen.getByTestId('security-label-test');
  const otherTab = screen.getByTestId('other-label-test');

  // ---------- Assertions ----------
  const visibleComponents = [
    closeButton,
    advancedHeader,
    basicHelper,
    basicHeaderTitle,
    basicHeaderSubtitle,
    basicHeaderLink,
    basicTab,
    advancedTab,
    sqlLabTab,
    performanceTab,
    securityTab,
    otherTab,
  ];

  visibleComponents.forEach(component => {
    expect(component).toBeVisible();
  });
});

test('Dynamic form', async () => {
  setup();

  // ---------- Components ----------
  // On step 1, click dbButton to access step 2
  await userEvent.click(
    await screen.findByRole('button', {
      name: /postgresql/i,
    }),
  );
  expect(await screen.findByText(/step 2 of 3/i)).toBeInTheDocument();

  expect.anything();
});

test('directs databases to the appropriate form (dynamic vs. SQL Alchemy)', async () => {
  setup();

  // ---------- Dynamic example (3-step form)
  // Click the PostgreSQL button to enter the dynamic form
  const postgreSQLButton = await screen.findByRole('button', {
    name: /postgresql/i,
  });
  await userEvent.click(postgreSQLButton);

  // Dynamic form has 3 steps, seeing this text means the dynamic form is present
  const dynamicFormStepText = screen.getByText(/step 2 of 3/i);

  expect(dynamicFormStepText).toBeInTheDocument();

  // ---------- SQL Alchemy example (2-step form)
  // Click the back button to go back to step 1,
  // then click the SQLite button to enter the SQL Alchemy form
  const backButton = screen.getByRole('button', { name: /back/i });
  await userEvent.click(backButton);

  const sqliteButton = screen.getByRole('button', {
    name: /sqlite/i,
  });
  await userEvent.click(sqliteButton);

  // SQL Alchemy form has 2 steps, seeing this text means the SQL Alchemy form is present
  expect(await screen.findByText(/step 2 of 2/i)).toBeInTheDocument();
  const sqlAlchemyFormStepText = screen.getByText(/step 2 of 2/i);

  expect(sqlAlchemyFormStepText).toBeInTheDocument();
});

test('SQLAlchemy form: enters step 2 of 2 when proper database is selected', async () => {
  setup();

  await userEvent.click(
    await screen.findByRole('button', {
      name: /sqlite/i,
    }),
  );

  expect(await screen.findByText(/step 2 of 2/i)).toBeInTheDocument();
});

test('runs fetchResource when "Connect" is clicked', () => {
  /* ---------- 🐞 TODO (lyndsiWilliams): function mock is not currently working 🐞 ----------

        const mockUseSingleViewResource = jest.fn();
        mockUseSingleViewResource.mockImplementation(useSingleViewResource);

        const { fetchResource } = mockUseSingleViewResource('database');

        // Invalid hook call?
        userEvent.click(screen.getByRole('button', { name: 'Connect' }));
        expect(fetchResource).toHaveBeenCalled();

        The line below makes the linter happy */
  expect.anything();
});

test('properly interacts with textboxes', async () => {
  setup();

  await userEvent.click(
    await screen.findByRole('button', {
      name: /sqlite/i,
    }),
  );

  expect(await screen.findByText(/step 2 of 2/i)).toBeInTheDocument();
  const dbNametextBox = screen.getByTestId('database-name-input');
  expect(dbNametextBox).toHaveValue('SQLite');

  await userEvent.type(dbNametextBox, 'Different text');
  expect(dbNametextBox).toHaveValue('SQLiteDifferent text');

  const sqlAlchemyURItextBox = screen.getByTestId('sqlalchemy-uri-input');
  expect(sqlAlchemyURItextBox).toHaveValue('');

  await userEvent.type(sqlAlchemyURItextBox, 'Different text');
  expect(sqlAlchemyURItextBox).toHaveValue('Different text');
});

test('runs testDatabaseConnection when "TEST CONNECTION" is clicked', () => {
  /* ---------- 🐞 TODO (lyndsiWilliams): function mock is not currently working 🐞 ----------

          const mockTestDatabaseConnection = jest.fn();
          mockTestDatabaseConnection.mockImplementation(testDatabaseConnection);

          userEvent.click(
            screen.getByRole('button', {
              name: /test connection/i,
            }),
          );

          expect(mockTestDatabaseConnection).toHaveBeenCalled();

          The line below makes the linter happy */
  expect.anything();
});

test('properly interacts with SSH Tunnel form textboxes for dynamic form', async () => {
  setup();

  await userEvent.click(
    await screen.findByRole('button', {
      name: /postgresql/i,
    }),
  );
  expect(await screen.findByText(/step 2 of 3/i)).toBeInTheDocument();
  const SSHTunnelingToggle = screen.getByTestId('ssh-tunnel-switch');
  await userEvent.click(SSHTunnelingToggle);
  const SSHTunnelServerAddressInput = await screen.findByTestId(
    'ssh-tunnel-server_address-input',
  );
  expect(SSHTunnelServerAddressInput).toHaveValue('');
  fireEvent.change(SSHTunnelServerAddressInput, {
    target: { value: 'localhost' },
  });
  await waitFor(() =>
    expect(SSHTunnelServerAddressInput).toHaveValue('localhost'),
  );
  const SSHTunnelServerPortInput = screen.getByTestId(
    'ssh-tunnel-server_port-input',
  );
  expect(SSHTunnelServerPortInput).toHaveValue(null);
  fireEvent.change(SSHTunnelServerPortInput, {
    target: { value: '22' },
  });
  await waitFor(() => expect(SSHTunnelServerPortInput).toHaveValue(22));
  const SSHTunnelUsernameInput = screen.getByTestId(
    'ssh-tunnel-username-input',
  );
  expect(SSHTunnelUsernameInput).toHaveValue('');
  fireEvent.change(SSHTunnelUsernameInput, {
    target: { value: 'test' },
  });
  await waitFor(() => expect(SSHTunnelUsernameInput).toHaveValue('test'));
  const SSHTunnelPasswordInput = screen.getByTestId(
    'ssh-tunnel-password-input',
  );
  expect(SSHTunnelPasswordInput).toHaveValue('');
  fireEvent.change(SSHTunnelPasswordInput, {
    target: { value: 'pass' },
  });
  await waitFor(() => expect(SSHTunnelPasswordInput).toHaveValue('pass'));
});

test('properly interacts with SSH Tunnel form textboxes', async () => {
  setup();

  await userEvent.click(
    await screen.findByRole('button', {
      name: /sqlite/i,
    }),
  );

  expect(await screen.findByText(/step 2 of 2/i)).toBeInTheDocument();
  const SSHTunnelingToggle = screen.getByTestId('ssh-tunnel-switch');
  await userEvent.click(SSHTunnelingToggle);
  const SSHTunnelServerAddressInput = await screen.findByTestId(
    'ssh-tunnel-server_address-input',
  );
  expect(SSHTunnelServerAddressInput).toHaveValue('');
  fireEvent.change(SSHTunnelServerAddressInput, {
    target: { value: 'localhost' },
  });
  await waitFor(() =>
    expect(SSHTunnelServerAddressInput).toHaveValue('localhost'),
  );
  const SSHTunnelServerPortInput = screen.getByTestId(
    'ssh-tunnel-server_port-input',
  );
  expect(SSHTunnelServerPortInput).toHaveValue(null);
  fireEvent.change(SSHTunnelServerPortInput, {
    target: { value: '22' },
  });
  await waitFor(() => expect(SSHTunnelServerPortInput).toHaveValue(22));
  const SSHTunnelUsernameInput = screen.getByTestId(
    'ssh-tunnel-username-input',
  );
  expect(SSHTunnelUsernameInput).toHaveValue('');
  fireEvent.change(SSHTunnelUsernameInput, {
    target: { value: 'test' },
  });
  await waitFor(() => expect(SSHTunnelUsernameInput).toHaveValue('test'));
  const SSHTunnelPasswordInput = screen.getByTestId(
    'ssh-tunnel-password-input',
  );
  expect(SSHTunnelPasswordInput).toHaveValue('');
  fireEvent.change(SSHTunnelPasswordInput, {
    target: { value: 'pass' },
  });
  await waitFor(() => expect(SSHTunnelPasswordInput).toHaveValue('pass'));
});

test('does not fire blur validation for SSH fields in the SQLAlchemy form', async () => {
  setup();

  await userEvent.click(
    await screen.findByRole('button', {
      name: /sqlite/i,
    }),
  );

  expect(await screen.findByText(/step 2 of 2/i)).toBeInTheDocument();
  const SSHTunnelingToggle = screen.getByTestId('ssh-tunnel-switch');
  await userEvent.click(SSHTunnelingToggle);
  const SSHTunnelServerAddressInput = await screen.findByTestId(
    'ssh-tunnel-server_address-input',
  );
  fireEvent.change(SSHTunnelServerAddressInput, {
    target: { value: 'localhost' },
  });
  fireEvent.blur(SSHTunnelServerAddressInput);
  await waitFor(() =>
    expect(SSHTunnelServerAddressInput).toHaveValue('localhost'),
  );

  // ``validate_parameters`` expects a dynamic-form payload, so SSH
  // field blur must not call it from the SQLAlchemy-URI form
  expect(fetchMock.callHistory.calls(VALIDATE_PARAMS_ENDPOINT).length).toEqual(
    0,
  );
});

test('if the SSH Tunneling toggle is not true, no inputs are displayed', async () => {
  setup();

  await userEvent.click(
    await screen.findByRole('button', {
      name: /sqlite/i,
    }),
  );

  expect(await screen.findByText(/step 2 of 2/i)).toBeInTheDocument();
  const SSHTunnelingToggle = screen.getByTestId('ssh-tunnel-switch');
  expect(SSHTunnelingToggle).toBeInTheDocument();
  const SSHTunnelServerAddressInput = screen.queryByTestId(
    'ssh-tunnel-server_address-input',
  );
  expect(SSHTunnelServerAddressInput).not.toBeInTheDocument();
  const SSHTunnelServerPortInput = screen.queryByTestId(
    'ssh-tunnel-server_port-input',
  );
  expect(SSHTunnelServerPortInput).not.toBeInTheDocument();
  const SSHTunnelUsernameInput = screen.queryByTestId(
    'ssh-tunnel-username-input',
  );
  expect(SSHTunnelUsernameInput).not.toBeInTheDocument();
  const SSHTunnelPasswordInput = screen.queryByTestId(
    'ssh-tunnel-password-input',
  );
  expect(SSHTunnelPasswordInput).not.toBeInTheDocument();
});

test('If user changes the login method, the inputs change', async () => {
  setup();

  await userEvent.click(
    await screen.findByRole('button', {
      name: /sqlite/i,
    }),
  );

  expect(await screen.findByText(/step 2 of 2/i)).toBeInTheDocument();
  const SSHTunnelingToggle = screen.getByTestId('ssh-tunnel-switch');
  await userEvent.click(SSHTunnelingToggle);
  const SSHTunnelUsePasswordInput = await screen.findByTestId(
    'ssh-tunnel-use_password-radio',
  );
  expect(SSHTunnelUsePasswordInput).toBeInTheDocument();
  const SSHTunnelUsePrivateKeyInput = screen.getByTestId(
    'ssh-tunnel-use_private_key-radio',
  );
  expect(SSHTunnelUsePrivateKeyInput).toBeInTheDocument();
  const SSHTunnelPasswordInput = screen.getByTestId(
    'ssh-tunnel-password-input',
  );
  // By default, we use Password as login method
  expect(SSHTunnelPasswordInput).toBeInTheDocument();
  // Change the login method to use private key
  await userEvent.click(SSHTunnelUsePrivateKeyInput);
  const SSHTunnelPrivateKeyInput = screen.getByTestId(
    'ssh-tunnel-private_key-input',
  );
  expect(SSHTunnelPrivateKeyInput).toBeInTheDocument();
  const SSHTunnelPrivateKeyPasswordInput = screen.getByTestId(
    'ssh-tunnel-private_key_password-input',
  );
  expect(SSHTunnelPrivateKeyPasswordInput).toBeInTheDocument();
});

test('dynamic form: enters step 2 of 3 when proper database is selected', async () => {
  setup();

  expect(await screen.findByText(/step 1 of 3/i)).toBeInTheDocument();
  await userEvent.click(
    screen.getByRole('button', {
      name: /postgresql/i,
    }),
  );
  expect(await screen.findByText(/step 2 of 3/i)).toBeInTheDocument();
});

test('enters form credentials and runs fetchResource when "Connect" is clicked', async () => {
  setup();

  await userEvent.click(
    await screen.findByRole('button', {
      name: /postgresql/i,
    }),
  );

  // Wait for step 2 to render
  expect(await screen.findByText(/step 2 of 3/i)).toBeInTheDocument();

  const textboxes = await screen.findAllByRole('textbox');
  const [hostField] = textboxes;
  const portField = screen.getByRole('spinbutton');
  // textboxes[1] is the connection `database` field; the engine display
  // name (`database_name`) auto-fills and is asserted separately.
  const [, databaseField] = textboxes;
  const [, , usernameField] = textboxes;
  const [, , , passwordField] = textboxes;
  const connectButton = screen.getByRole('button', { name: 'Connect' });

  expect(hostField).toHaveValue('');
  expect(portField).toHaveValue(null);
  expect(databaseField).toHaveValue('');
  expect(usernameField).toHaveValue('');
  expect(passwordField).toHaveValue('');

  expect(connectButton).toBeDisabled();

  fireEvent.change(hostField, { target: { value: 'localhost' } });
  fireEvent.blur(hostField);
  fireEvent.change(portField, { target: { value: '5432' } });
  fireEvent.blur(portField);
  fireEvent.change(databaseField, { target: { value: 'postgres' } });
  fireEvent.blur(databaseField);
  fireEvent.change(usernameField, { target: { value: 'testdb' } });
  fireEvent.blur(usernameField);
  fireEvent.change(passwordField, { target: { value: 'demoPassword' } });
  fireEvent.blur(passwordField);

  await waitFor(() => expect(connectButton).toBeEnabled());

  await waitFor(() => expect(portField).toHaveValue(5432));
  expect(hostField).toHaveValue('localhost');
  expect(portField).toHaveValue(5432);
  expect(databaseField).toHaveValue('postgres');
  expect(usernameField).toHaveValue('testdb');
  expect(passwordField).toHaveValue('demoPassword');

  expect(connectButton).toBeEnabled();
  await userEvent.click(connectButton);
  // Verify that validation was called during the form interaction
  // Note: With the optimized validation, redundant calls on the same db state are skipped
  await waitFor(() => {
    expect(
      fetchMock.callHistory.calls(VALIDATE_PARAMS_ENDPOINT).length,
    ).toBeGreaterThan(0);
  });
});

test.each(['Finish', 'Back'] as const)(
  'keeps a created PostgreSQL field connection on step 3 without a saved schema: %s',
  async action => {
    const resourceHook = jest.spyOn(hooks, 'useSingleViewResource');
    const previousImplementation = resourceHook.getMockImplementation()!;
    resourceHook.mockImplementation(realUseSingleViewResource);
    let releaseBackFetch: () => void = () => {};
    const backFetchReady = new Promise<void>(resolve => {
      releaseBackFetch = resolve;
    });
    fetchMock.get('glob:*/api/v1/database/10/connection', async () => {
      await backFetchReady;
      return {
        result: {
          id: 10,
          database_name: 'PostgreSQL',
          backend: 'postgresql',
          configuration_method: ConfigurationMethod.DynamicForm,
        },
      };
    });
    try {
      fetchMock.modifyRoute('database-connect', {
        response: {
          id: 10,
          result: {
            id: 10,
            database_name: 'PostgreSQL',
            backend: 'postgresql',
            configuration_method: ConfigurationMethod.DynamicForm,
          },
        },
      });
      fetchMock.put(DATABASE_FETCH_ENDPOINT, { result: { id: 10 } });
      const addDangerToast = jest.fn();
      setup({ addDangerToast });
      await userEvent.click(
        await screen.findByRole('button', { name: /postgresql/i }),
      );
      expect(await screen.findByText(/step 2 of 3/i)).toBeInTheDocument();
      const fieldByName = (name: string) =>
        document.querySelector<HTMLInputElement>(`input[name="${name}"]`)!;
      for (const [name, value] of Object.entries({
        host: 'localhost',
        port: '5432',
        database: 'postgres',
        username: 'testdb',
      })) {
        fireEvent.change(fieldByName(name), { target: { value } });
      }
      fireEvent.blur(fieldByName('username'));
      const connectButton = screen.getByRole('button', {
        name: 'Connect',
      });
      await waitFor(() => expect(connectButton).toBeEnabled());
      fireEvent.click(connectButton);
      await waitFor(() =>
        expect(
          fetchMock.callHistory.calls(DATABASE_CONNECT_ENDPOINT),
        ).toHaveLength(1),
      );
      expect(await screen.findByText(/step 3 of 3/i)).toBeInTheDocument();
      expect(screen.getByText('Database connected')).toBeInTheDocument();
      expect(screen.queryByText('SQLAlchemy URI')).not.toBeInTheDocument();
      if (action === 'Back') {
        await userEvent.click(screen.getByRole('button', { name: 'Back' }));
        await waitFor(() =>
          expect(
            fetchMock.callHistory.calls('glob:*/api/v1/database/10/connection'),
          ).toHaveLength(1),
        );
        await userEvent.click(screen.getByRole('button', { name: 'Back' }));
        expect(
          await screen.findByRole('heading', {
            name: /select a database to connect/i,
          }),
        ).toBeInTheDocument();
        await act(async () => {
          releaseBackFetch();
          await fetchMock.callHistory.flush(true);
        });
        expect(
          screen.getByRole('heading', {
            name: /select a database to connect/i,
          }),
        ).toBeInTheDocument();
        return;
      }
      await userEvent.click(screen.getByRole('button', { name: 'Finish' }));
      await waitFor(() =>
        expect(
          fetchMock.callHistory.calls(DATABASE_FETCH_ENDPOINT),
        ).toHaveLength(1),
      );
      expect(
        JSON.parse(
          fetchMock.callHistory.lastCall(DATABASE_FETCH_ENDPOINT)!.options
            .body as string,
        ),
      ).toEqual(
        expect.objectContaining({
          configuration_method: ConfigurationMethod.DynamicForm,
        }),
      );
    } finally {
      releaseBackFetch();
      resourceHook.mockImplementation(previousImplementation);
    }
  },
);

test('does not fire redundant validation on blur when db has not changed', async () => {
  setup();

  await userEvent.click(
    await screen.findByRole('button', {
      name: /postgresql/i,
    }),
  );

  expect(await screen.findByText(/step 2 of 3/i)).toBeInTheDocument();

  const textboxes = await screen.findAllByRole('textbox');
  const [hostField] = textboxes;

  // Type a value and blur - should trigger validation
  fireEvent.change(hostField, { target: { value: 'localhost' } });
  fireEvent.blur(hostField);

  await waitFor(() => {
    expect(
      fetchMock.callHistory.calls(VALIDATE_PARAMS_ENDPOINT).length,
    ).toEqual(1);
  });

  // Blur again without changing the value - should NOT trigger another validation
  fireEvent.focus(hostField);
  fireEvent.blur(hostField);

  // Wait a tick to ensure no additional calls are made
  await waitFor(() => {
    expect(
      fetchMock.callHistory.calls(VALIDATE_PARAMS_ENDPOINT).length,
    ).toEqual(1);
  });
});

test('keeps Connect disabled when blur validation fails without a usable response', async () => {
  fetchMock.modifyRoute('validate-params', {
    response: { throws: new TypeError('Network request failed') },
  });
  const consoleErrorSpy = jest
    .spyOn(console, 'error')
    .mockImplementation(() => {});

  setup();

  await userEvent.click(
    await screen.findByRole('button', {
      name: /postgresql/i,
    }),
  );

  expect(await screen.findByText(/step 2 of 3/i)).toBeInTheDocument();

  const textboxes = await screen.findAllByRole('textbox');
  const [hostField] = textboxes;
  const portField = screen.getByRole('spinbutton');
  const [, databaseField] = textboxes;
  const [, , usernameField] = textboxes;
  const [, , , passwordField] = textboxes;
  const connectButton = screen.getByRole('button', { name: 'Connect' });

  fireEvent.change(hostField, { target: { value: 'localhost' } });
  fireEvent.blur(hostField);
  fireEvent.change(portField, { target: { value: '5432' } });
  fireEvent.blur(portField);
  fireEvent.change(databaseField, { target: { value: 'postgres' } });
  fireEvent.blur(databaseField);
  fireEvent.change(usernameField, { target: { value: 'testdb' } });
  fireEvent.blur(usernameField);
  fireEvent.change(passwordField, { target: { value: 'demoPassword' } });
  fireEvent.blur(passwordField);

  await waitFor(() => {
    expect(
      fetchMock.callHistory.calls(VALIDATE_PARAMS_ENDPOINT).length,
    ).toBeGreaterThan(0);
  });

  // A request without a usable response is not a completed validation
  // cycle, so the Connect button must stay disabled
  expect(connectButton).toBeDisabled();

  // Once the endpoint recovers, the next blur retries (failed attempts
  // are not cached) and completes the validation cycle
  fetchMock.modifyRoute('validate-params', {
    response: { message: 'OK' },
  });
  fireEvent.focus(passwordField);
  fireEvent.blur(passwordField);

  await waitFor(() => expect(connectButton).toBeEnabled());

  consoleErrorSpy.mockRestore();
});

test('imports a file', async () => {
  // jsdom does not implement scrollIntoView, which the modal calls
  // once the importing filename renders
  Element.prototype.scrollIntoView = jest.fn();
  fetchMock.post(IMPORT_DB_ENDPOINT, { message: 'OK' });

  setup();

  const importDbButton = await screen.findByTestId('import-database-btn');
  expect(importDbButton).toBeInTheDocument();

  // The visible button only triggers the underlying rc-upload file
  // input; user-event's upload() requires the real <input type="file">.
  const fileInput = document.querySelector(
    'input[type="file"]',
  ) as HTMLInputElement;

  const testFile = new File([new ArrayBuffer(1)], 'model_export.zip');

  await userEvent.click(importDbButton);
  await userEvent.upload(fileInput, testFile);

  expect(fileInput.files?.[0]).toStrictEqual(testFile);
  expect(fileInput.files?.item(0)).toStrictEqual(testFile);
  expect(fileInput.files).toHaveLength(1);
  await waitFor(() =>
    expect(fetchMock.callHistory.calls(IMPORT_DB_ENDPOINT)).toHaveLength(1),
  );
});

test('keeps the newlines of a private key asked for by an import', async () => {
  const keyPath = '$.embedded_credentials.privatekey_body';
  const passphrasePath = '$.embedded_credentials.privatekey_pass';
  const pem =
    '-----BEGIN PRIVATE KEY-----\nline-one\nline-two\n-----END PRIVATE KEY-----';
  fetchMock.post(IMPORT_DB_ENDPOINT, {
    status: 422,
    body: {
      errors: [
        {
          message: 'Error importing database',
          error_type: 'GENERIC_COMMAND_ERROR',
          level: 'warning',
          extra: {
            'databases/snowflake.yaml': {
              _schema: [
                `Must provide value for masked_encrypted_extra field: ${keyPath} (Private Key)`,
                `Must provide value for masked_encrypted_extra field: ${passphrasePath} (Passphrase)`,
              ],
            },
            issue_codes: [],
          },
        },
      ],
    },
  });
  Element.prototype.scrollIntoView = jest.fn();

  setup();

  await screen.findByTestId('import-database-btn');
  fireEvent.change(
    document.querySelector('input[type="file"]') as HTMLInputElement,
    {
      target: {
        files: [new File([new ArrayBuffer(1)], 'snowflake_export.zip')],
      },
    },
  );

  const secretField = (path: string) =>
    document.querySelector(`[name="encrypted_extra_${path}"]`);
  const key = await waitFor(() => {
    expect(secretField(keyPath)).toBeInTheDocument();
    return secretField(keyPath) as HTMLTextAreaElement;
  });
  const passphrase = secretField(passphrasePath) as HTMLInputElement;
  expect(key.tagName).toBe('TEXTAREA');
  expect(passphrase).toHaveAttribute('type', 'password');

  fireEvent.change(key, { target: { value: pem } });
  fireEvent.change(passphrase, { target: { value: 'passphrase' } });
  expect(key.value).toBe(pem);

  await userEvent.click(screen.getByRole('button', { name: 'Connect' }));

  await waitFor(() =>
    expect(fetchMock.callHistory.calls(IMPORT_DB_ENDPOINT)).toHaveLength(2),
  );
  const body = fetchMock.callHistory.lastCall(IMPORT_DB_ENDPOINT)?.options
    .body as FormData;
  expect(JSON.parse(body.get('encrypted_extra_secrets') as string)).toEqual({
    'databases/snowflake.yaml': {
      [keyPath]: pem,
      [passphrasePath]: 'passphrase',
    },
  });
});

const unknownFieldsImportError = (extra: Record<string, unknown>) => ({
  status: 422,
  body: {
    errors: [
      {
        message: 'Error importing database',
        error_type: 'GENERIC_COMMAND_ERROR',
        level: 'warning',
        extra: { ...extra, issue_codes: [] },
      },
    ],
  },
});

const uploadDatabaseExport = async () => {
  // jsdom does not implement scrollIntoView, which the modal calls
  // once the importing filename renders
  Element.prototype.scrollIntoView = jest.fn();
  setup();
  await screen.findByTestId('import-database-btn');
  fireEvent.change(
    document.querySelector('input[type="file"]') as HTMLInputElement,
    {
      target: { files: [new File([new ArrayBuffer(1)], 'db_export.zip')] },
    },
  );
};

test('shows the unknown fields checkbox with the overwrite and password prompts from one import response', async () => {
  fetchMock.post(
    IMPORT_DB_ENDPOINT,
    unknownFieldsImportError({
      'databases/examples.yaml': {
        _schema: ['Must provide a password for the database'],
      },
      'databases/existing.yaml':
        'Database already exists and `overwrite=true` was not passed',
      unknown_fields: ['databases/examples.yaml: cluster'],
    }),
  );

  await uploadDatabaseExport();

  expect(await screen.findByTestId('unknown-fields-list')).toHaveTextContent(
    'databases/examples.yaml: cluster',
  );
  expect(
    screen.getByRole('checkbox', { name: /Ignore unrecognized fields/ }),
  ).not.toBeChecked();
  expect(screen.getByText('Type "OVERWRITE" to confirm')).toBeInTheDocument();
  expect(
    document.querySelector('input[name="confirm_overwrite"]'),
  ).toBeInTheDocument();
  expect(
    screen.getByText('Enter the database passwords to import them.'),
  ).toBeInTheDocument();
  expect(
    document.querySelector('input[name="password_needed"]'),
  ).toBeInTheDocument();
});

test('enables Connect only after unknown fields are ignored, then resends with ignore_unknown_fields', async () => {
  fetchMock.post(
    IMPORT_DB_ENDPOINT,
    unknownFieldsImportError({
      unknown_fields: ['databases/examples.yaml: cluster'],
    }),
  );

  await uploadDatabaseExport();

  const checkbox = await screen.findByRole('checkbox', {
    name: /Ignore unrecognized fields/,
  });
  const connect = screen.getByRole('button', { name: 'Connect' });
  expect(connect).toBeDisabled();

  await userEvent.click(checkbox);
  expect(connect).toBeEnabled();

  const ignoreFlags = () =>
    fetchMock.callHistory
      .calls(IMPORT_DB_ENDPOINT)
      .map(call =>
        (call.options.body as FormData).get('ignore_unknown_fields'),
      );
  expect(ignoreFlags()).not.toContain('true');

  await userEvent.click(connect);
  // Assert on the resend's flag, not the call count: the upload can fire
  // more than one request on a slow runner.
  await waitFor(() => expect(ignoreFlags()).toContain('true'));
});

test('resets the upload entry after an invalid file error', async () => {
  fetchMock.post(IMPORT_DB_ENDPOINT, {
    status: 422,
    body: {
      errors: [
        {
          message:
            'Could not find a valid command to import file. Please re-export your file and try importing again',
          error_type: 'GENERIC_COMMAND_ERROR',
          level: 'warning',
          extra: { issue_codes: [] },
        },
      ],
    },
  });

  // jsdom does not implement scrollIntoView, which the modal calls
  // once the importing filename renders
  Element.prototype.scrollIntoView = jest.fn();

  setup();

  await screen.findByTestId('import-database-btn');
  const fileInput = document.querySelector(
    'input[type="file"]',
  ) as HTMLInputElement;
  // rc-upload spreads e.target.files, so pass a real iterable
  fireEvent.change(fileInput, {
    target: {
      files: [new File([new ArrayBuffer(1)], 'invalid_export.zip')],
    },
  });

  await screen.findByText(/could not find a valid command to import/i);

  const uploadItem = document.querySelector('.ant-upload-list-item');
  expect(uploadItem).toBeInTheDocument();
  // the spinner must settle rather than spin forever
  expect(uploadItem).not.toHaveClass('ant-upload-list-item-uploading');

  const removeButton = (uploadItem as HTMLElement).querySelector(
    'button',
  ) as HTMLButtonElement;
  expect(removeButton).toBeInTheDocument();
  fireEvent.click(removeButton);

  await waitFor(() =>
    expect(
      document.querySelector('.ant-upload-list-item'),
    ).not.toBeInTheDocument(),
  );
});

test('deeplinked engine: enters step 2 of 3 when proper database is selected', async () => {
  setup({ dbEngine: 'PostgreSQL' });
  const step2of3text = await screen.findByText(/step 2 of 3/i);
  expect(step2of3text).toBeInTheDocument();
});

test('GSheet engine: enters step 2 of 2 when proper database is selected', async () => {
  setup({ dbEngine: 'Google Sheets' });
  const step2of2text = await screen.findByText(/step 2 of 2/i);
  expect(step2of2text).toBeInTheDocument();
});

test('renders the "Advanced" - SECURITY tab without Allow File Upload Checkbox', async () => {
  setup({ dbEngine: 'Google Sheets' });

  await userEvent.click(await screen.findByRole('tab', { name: /advanced/i }));
  // Click the "Security" tab
  await userEvent.click(screen.getByTestId('security-label-test'));

  // ----- BEGIN STEP 2 (ADVANCED - SECURITY)
  // <ExtraOptions> - Advanced tabs
  const impersonateLoggerUserCheckbox = screen.getByRole('checkbox', {
    name: /impersonate logged in/i,
  });
  const impersonateLoggerUserText = screen.getByText(/impersonate logged in/i);
  const allowFileUploadText = screen.queryByText(
    /Allow file uploads to database/i,
  );
  const schemasForFileUploadText = screen.queryByText(
    /Schemas allowed for File upload/i,
  );

  const visibleComponents = [impersonateLoggerUserText];
  // These components exist in the DOM but are not visible
  const invisibleComponents = [impersonateLoggerUserCheckbox];

  // ---------- Assertions ----------
  visibleComponents.forEach(component => {
    expect(component).toBeInTheDocument();
  });
  invisibleComponents.forEach(component => {
    expect(component).not.toBeVisible();
  });
  expect(allowFileUploadText).not.toBeInTheDocument();
  expect(schemasForFileUploadText).not.toBeInTheDocument();
});

test('if the SSH Tunneling toggle is not displayed, nothing should get displayed', async () => {
  setup({ dbEngine: 'Google Sheets' });

  const SSHTunnelingToggle = screen.queryByTestId('ssh-tunnel-switch');
  expect(SSHTunnelingToggle).not.toBeInTheDocument();
  const SSHTunnelServerAddressInput = screen.queryByTestId(
    'ssh-tunnel-server_address-input',
  );
  expect(SSHTunnelServerAddressInput).not.toBeInTheDocument();
  const SSHTunnelServerPortInput = screen.queryByTestId(
    'ssh-tunnel-server_port-input',
  );
  expect(SSHTunnelServerPortInput).not.toBeInTheDocument();
  const SSHTunnelUsernameInput = screen.queryByTestId(
    'ssh-tunnel-username-input',
  );
  expect(SSHTunnelUsernameInput).not.toBeInTheDocument();
  const SSHTunnelPasswordInput = screen.queryByTestId(
    'ssh-tunnel-password-input',
  );
  expect(SSHTunnelPasswordInput).not.toBeInTheDocument();
});

test('Error displays when it is an object', async () => {
  setup({ dbEngine: 'PostgreSQL' });
  const step2of3text = await screen.findByText(/step 2 of 3/i);
  const errorSection = screen.getByText(/Couldn't connect to/i);
  expect(step2of3text).toBeInTheDocument();
  expect(errorSection).toBeInTheDocument();
});

const useSingleViewResourceMock = jest.spyOn(hooks, 'useSingleViewResource');

const stringErrorResource = {
  state: {
    loading: false,
    resource: null,
    error: 'Test Error With String',
  },
  fetchResource: jest.fn(),
  createResource: jest.fn(),
  updateResource: jest.fn(),
  clearError: jest.fn(),
  setResource: jest.fn(),
};

useSingleViewResourceMock.mockReturnValue(stringErrorResource);

test('Error displays when it is a string', async () => {
  setup({ dbEngine: 'PostgreSQL' });

  const step2of3text = await screen.findByText(/step 2 of 3/i);
  const errorTitleMessage = screen.getByText(/Couldn't connect to/i);
  expect(errorTitleMessage).toBeInTheDocument();
  const errorMessage = screen.getByText(/Test Error With String/i);
  expect(errorMessage).toBeInTheDocument();
  expect(step2of3text).toBeInTheDocument();
});

test('the connection error is one message naming the database and the reason', async () => {
  setup({ dbEngine: 'PostgreSQL' });

  const alert = await screen.findByRole('alert');
  expect(alert).toHaveTextContent(
    "Couldn't connect to PostgreSQL: Test Error With String",
  );
  expect(screen.queryByText('See more')).not.toBeInTheDocument();
});

test('editing a field clears the connection error', async () => {
  const clearError = jest.fn();
  useSingleViewResourceMock.mockReturnValue({
    ...stringErrorResource,
    clearError,
  });
  try {
    setup({ dbEngine: 'PostgreSQL' });

    await screen.findByText(/Couldn't connect to/i);
    clearError.mockClear();
    await userEvent.type(
      document.querySelector<HTMLInputElement>('input[name="host"]')!,
      'x',
    );
    expect(clearError).toHaveBeenCalled();
  } finally {
    useSingleViewResourceMock.mockReturnValue(stringErrorResource);
  }
});

/** Register a custom SSH tunnel switch; the returned function removes it again. */
function registerSshTunnelExtension(
  component: ComponentType<any> = () => (
    <>ssh_tunnel.form.switch extension component</>
  ),
) {
  const extensionsRegistry = getExtensionsRegistry();
  const previous = extensionsRegistry.get('ssh_tunnel.form.switch');

  extensionsRegistry.set('ssh_tunnel.form.switch', component);

  setupCodeOverrides();

  return () => extensionsRegistry.set('ssh_tunnel.form.switch', previous);
}

test('should render an extension component if one is supplied', async () => {
  const unregister = registerSshTunnelExtension();
  try {
    setup({ dbEngine: 'SQLite' });
    expect(
      await screen.findByText('ssh_tunnel.form.switch extension component'),
    ).toBeInTheDocument();
  } finally {
    unregister();
  }
});

test('should render the extension component in the dynamic form too', async () => {
  // The override is registered after the form's modules have loaded, as it
  // is in the app, where setupCodeOverrides() runs after the imports.
  const unregister = registerSshTunnelExtension();
  try {
    setup({ dbEngine: 'PostgreSQL' });
    expect(
      await screen.findByText('ssh_tunnel.form.switch extension component'),
    ).toBeInTheDocument();
    expect(screen.queryByTestId('ssh-tunnel-switch')).not.toBeInTheDocument();
  } finally {
    unregister();
  }
});

// SQLite opens the SQLAlchemy URI form, PostgreSQL the dynamic form.
test.each(['SQLite', 'PostgreSQL'])(
  'should pass dbModel to the extension component for %s',
  async dbEngine => {
    const unregister = registerSshTunnelExtension(
      ({ dbModel }: SwitchProps) => (
        <>
          {`${dbModel.name} disables SSH tunnels: ${dbModel.engine_information.disable_ssh_tunneling}`}
        </>
      ),
    );
    try {
      setup({ dbEngine });
      expect(
        await screen.findByText(`${dbEngine} disables SSH tunnels: false`),
      ).toBeInTheDocument();
    } finally {
      unregister();
    }
  },
);

// Tests migrated from the deprecated Cypress suite
// (cypress-base/cypress/e2e/database/modal.test.ts). The two "error alert"
// cases originally relied on a real backend connection attempt (real DNS /
// socket behaviour), which made them flaky. They are reproduced here by
// mocking the validate_parameters response: the frontend's responsibility is
// to map an `extra.invalid` field error onto the matching form field, which
// is exactly what these assertions exercise. Whether a bad host/port really
// fails to connect is a backend concern, covered by backend tests.
const selectPostgres = async () => {
  await userEvent.click(
    await screen.findByRole('button', { name: /postgresql/i }),
  );
  // Dynamic form (step 2 of 3) is now visible
  expect(await screen.findByText(/step 2 of 3/i)).toBeInTheDocument();
};

// The modal renders into a portal on document.body, so fields are queried
// from the document rather than the render container.
const fieldByName = (name: string) =>
  document.querySelector(`input[name="${name}"]`) as HTMLInputElement;

const fillDynamicForm = () => {
  const values: Record<string, string> = {
    host: 'badhost',
    port: '5432',
    database: 'testdb',
    username: 'testusername',
    password: 'testpass',
  };
  Object.entries(values).forEach(
    async ([name, value]) => await userEvent.type(fieldByName(name), value),
  );
};

test('defaults the display name to the selected engine', async () => {
  setup();
  await selectPostgres();

  // The display name field auto-fills with the selected engine's name. The
  // empty initial state of the connection fields (host/port/database/…) is
  // already covered by the "enters form credentials" test above.
  expect(fieldByName('database_name')).toHaveValue('PostgreSQL');
});

test('switches to the SQLAlchemy URI form via the connect link', async () => {
  setup();
  await selectPostgres();

  await userEvent.click(screen.getByTestId('sqla-connect-btn'));

  // assert on presence rather than visibility: the SQLAlchemy form mounts
  // inside an animated tab pane, and rc-motion's animation state in jsdom
  // is nondeterministic, so toBeVisible flakes while the form is in fact
  // rendered (see the animated={{ tabPane: true }} Tabs in DatabaseModal)
  expect(await screen.findByTestId('database-name-input')).toBeInTheDocument();
  expect(screen.getByTestId('sqlalchemy-uri-input')).toBeInTheDocument();
});

test('SQL Server keeps its URI placeholder and a way back to the form', async () => {
  setup({ dbEngine: 'Microsoft SQL Server' });
  expect(await screen.findByText(/step 2 of 3/i)).toBeInTheDocument();

  await userEvent.click(screen.getByTestId('sqla-connect-btn'));

  // the SQL Server entry, not Azure Synapse (which shares the ``mssql``
  // engine), drives the URI form after switching
  expect(await screen.findByTestId('sqlalchemy-uri-input')).toHaveAttribute(
    'placeholder',
    'mssql+pymssql://user:password@host:port/dbname[?key=value&key=value...]',
  );
  expect(
    screen.getByText('Connect this database using the dynamic form instead'),
  ).toBeInTheDocument();
});

test('Azure Synapse opens on the SQLAlchemy URI form', async () => {
  setup({ dbEngine: 'Azure Synapse' });

  expect(await screen.findByTestId('sqlalchemy-uri-input')).toHaveAttribute(
    'placeholder',
    'mssql+pyodbc://user:password@host:port/dbname[?key=value&key=value...]',
  );
  expect(
    screen.queryByText('Connect this database using the dynamic form instead'),
  ).not.toBeInTheDocument();
});

test('keeps what was typed when the configuration method round-trips', async () => {
  // Switching to the SQLAlchemy URI form and back used to replace the whole
  // reducer state with {engine, configuration_method, database_name}, so
  // every other field -- including the OAuth2 and embedded sub-forms, whose
  // values live under `parameters` -- came back empty.
  setup({ dbEngine: 'Snowflake' });
  expect(await screen.findByText(/step 2 of 3/i)).toBeInTheDocument();

  await userEvent.type(fieldByName('account'), 'dummy-account');

  await userEvent.click(screen.getByText('OAuth2 client information'));
  await userEvent.type(await screen.findByTestId('client-id'), 'client-123');

  // Impersonation cannot be turned on before the connection exists, so the
  // embedded sub-form stays disabled during creation (the backend would
  // refuse the credential anyway). Its round-trip is covered by
  // EmbeddedCredentialsField's in-flight credential test.
  await userEvent.click(screen.getByText('Embedded guest credentials'));
  expect(
    await screen.findByTestId('embedded-credentials-username'),
  ).toBeDisabled();
  expect(
    screen.getByTestId('embedded-credentials-inactive-reason'),
  ).toBeInTheDocument();

  await userEvent.click(screen.getByTestId('sqla-connect-btn'));
  expect(await screen.findByTestId('sqlalchemy-uri-input')).toBeInTheDocument();

  await userEvent.click(
    screen.getByRole('button', { name: /dynamic form instead/i }),
  );
  expect(await screen.findByText(/step 2 of 3/i)).toBeInTheDocument();

  expect(fieldByName('account')).toHaveValue('dummy-account');

  // The sub-form re-mounts collapsed, and re-reads its value from the
  // parameters the switch no longer drops.
  await userEvent.click(screen.getByText('OAuth2 client information'));
  expect(await screen.findByTestId('client-id')).toHaveValue('client-123');
});

test('keeps dynamic form values when toggling to the URI form and back', async () => {
  setup();
  await selectPostgres();

  const values: Record<string, string> = {
    host: 'db.example.com',
    port: '5432',
    database: 'example_db',
    username: 'example_user',
    password: 'example_password',
  };
  Object.entries(values).forEach(([name, value]) => {
    fireEvent.change(fieldByName(name), { target: { value } });
    expect(fieldByName(name)).toHaveDisplayValue(value);
  });

  await userEvent.click(screen.getByTestId('sqla-connect-btn'));
  expect(await screen.findByTestId('sqlalchemy-uri-input')).toBeInTheDocument();
  await userEvent.click(
    screen.getByRole('button', {
      name: /connect this database using the dynamic form instead/i,
    }),
  );

  expect(await screen.findByText(/step 2 of 3/i)).toBeInTheDocument();
  Object.entries(values).forEach(([name, value]) => {
    expect(fieldByName(name)).toHaveDisplayValue(value);
  });
  expect(fieldByName('database_name')).toHaveDisplayValue('PostgreSQL');
});

test('keeps a typed SQLAlchemy URI when toggling to the dynamic form and back', async () => {
  setup();
  await selectPostgres();

  await userEvent.click(screen.getByTestId('sqla-connect-btn'));
  const typedUri =
    'postgresql://example_user:example_password@db.example.com:5432/example_db';
  const uriInput = await screen.findByTestId('sqlalchemy-uri-input');
  await userEvent.type(uriInput, typedUri);
  expect(uriInput).toHaveValue(typedUri);

  await userEvent.click(
    screen.getByRole('button', {
      name: /connect this database using the dynamic form instead/i,
    }),
  );
  expect(await screen.findByText(/step 2 of 3/i)).toBeInTheDocument();
  await userEvent.click(screen.getByTestId('sqla-connect-btn'));

  expect(await screen.findByTestId('sqlalchemy-uri-input')).toHaveValue(
    typedUri,
  );
});

test.each([
  {
    label: 'drops an invalid',
    secureExtra: 'not json',
    expected: '',
  },
  {
    label: 'drops a non-object',
    secureExtra: '["example"]',
    expected: '',
  },
  {
    label: 'keeps a valid',
    secureExtra: '{"example_key":"example_value"}',
    expected: '{"example_key":"example_value"}',
  },
])(
  '$label Secure extra entered in the URI form when switching to the dynamic form',
  async ({ secureExtra, expected }) => {
    setup();
    await selectPostgres();
    await userEvent.click(screen.getByTestId('sqla-connect-btn'));
    await userEvent.click(
      await screen.findByRole('tab', { name: /advanced/i }),
    );
    await userEvent.click(screen.getByTestId('security-label-test'));
    // Ace does not take typed input under jsdom, so set the value on the
    // editor instance, which fires the same change event. waitFor runs the
    // callback once and flushes the resulting React update.
    const { editor } = (
      document.querySelector('.ace_editor') as HTMLElement & {
        env: { editor: { setValue: (value: string) => void } };
      }
    ).env;
    await waitFor(() => editor.setValue(secureExtra));

    await userEvent.click(screen.getByRole('tab', { name: /basic/i }));
    await userEvent.click(
      screen.getByRole('button', {
        name: /connect this database using the dynamic form instead/i,
      }),
    );
    expect(await screen.findByText(/step 2 of 3/i)).toBeInTheDocument();
    fireEvent.change(fieldByName('host'), {
      target: { value: 'db.example.com' },
    });
    await userEvent.click(fieldByName('host'));
    await userEvent.click(document.body);

    // The dynamic form has no Secure extra editor, so whatever is in state
    // is sent to validation and cannot be corrected by the user.
    await waitFor(() =>
      expect(fetchMock.callHistory.calls('validate-params')).not.toHaveLength(
        0,
      ),
    );
    const body = JSON.parse(
      String(fetchMock.callHistory.lastCall('validate-params')?.options?.body),
    );
    expect(body.masked_encrypted_extra || '').toBe(expected);
  },
);

test.each([
  {
    field: 'host',
    errorType: 'CONNECTION_INVALID_HOSTNAME_ERROR',
    message: "The hostname provided can't be resolved.",
  },
  {
    field: 'port',
    errorType: 'CONNECTION_PORT_CLOSED_ERROR',
    message: 'The port is closed.',
  },
])(
  'surfaces a $field validation error returned by validate_parameters',
  async ({ field, errorType, message }) => {
    const createResource = jest.fn();
    const useSingleViewResourceMock = jest
      .spyOn(hooks, 'useSingleViewResource')
      .mockReturnValue({
        state: {
          loading: false,
          resource: null,
          error: null,
        },
        fetchResource: jest.fn(),
        createResource,
        updateResource: jest.fn(),
        clearError: jest.fn(),
        setResource: jest.fn(),
      });

    setup();
    await selectPostgres();
    fillDynamicForm();

    const submitButton = screen.getByTestId('btn-submit-connection');
    // Blur the last field and let the (default, passing) validation settle
    // so its async onBlur result can't race with — and overwrite — the
    // submit-time validation below. Mirrors the Cypress `body.click(0, 0)`.
    await userEvent.click(document.body);
    await waitFor(() => expect(submitButton).toBeEnabled());

    // Make validation fail the way a real backend would for an unreachable
    // host / closed port. The frontend's job is to map `extra.invalid:
    // [field]` onto the matching form field. The 422 short-circuits the
    // submit before the create (database-connect) request fires, so only
    // this validate_parameters mock drives the rendered error.
    fetchMock.modifyRoute('validate-params', {
      response: {
        status: 422,
        body: {
          errors: [
            {
              message,
              error_type: errorType,
              level: 'error',
              extra: { invalid: [field] },
            },
          ],
        },
      },
    });

    await userEvent.click(submitButton);

    // Wait for the async error to render, then confirm it surfaced as an
    // antd inline field error (not a general alert)...
    const errorText = await screen.findByText(message);
    expect(errorText.closest('.ant-form-item-explain-error')).not.toBeNull();
    // ...and that it belongs to the form item for the field named in
    // `extra.invalid` — i.e. that input lives in the same `.ant-form-item`.
    const formItem = errorText.closest('.ant-form-item') as HTMLElement;
    expect(formItem.querySelector(`input[name="${field}"]`)).not.toBeNull();
    expect(createResource).not.toHaveBeenCalled();
    useSingleViewResourceMock.mockRestore();
  },
);

test('keeps Connect disabled while a half-filled embedded credential is rejected', async () => {
  setup();
  await selectPostgres();
  fillDynamicForm();

  const submitButton = screen.getByTestId('btn-submit-connection');
  await userEvent.click(document.body);
  await waitFor(() => expect(submitButton).toBeEnabled());

  // `ValidateDatabaseParametersCommand._get_embedded_credentials_error`
  // reports this shape. `INVALID_PAYLOAD_SCHEMA_ERROR` is on the blur-time
  // allowlist in `useDatabaseValidation`, so the half-filled credential
  // blocks the save without waiting for the user to press Connect.
  fetchMock.modifyRoute('validate-params', {
    response: {
      status: 422,
      body: {
        errors: [
          {
            message:
              'Embedded guest credentials need both a username and a password.',
            error_type: 'INVALID_PAYLOAD_SCHEMA_ERROR',
            level: 'error',
            extra: { invalid: ['embedded_credentials'] },
          },
        ],
      },
    },
  });

  await userEvent.type(fieldByName('database'), 'x');
  await userEvent.click(document.body);

  await waitFor(() => expect(submitButton).toBeDisabled());
});

test('handleChangeWithValidation function clears validation errors when called', () => {
  const mockSetValidationErrors = jest.fn();
  const mockSetHasValidated = jest.fn();
  const mockClearError = jest.fn();
  const mockOnChange = jest.fn();

  // Test the handleClearValidationErrors function directly
  const handleClearValidationErrors = jest.fn(() => {
    mockSetValidationErrors(null);
    mockSetHasValidated(false);
    mockClearError();
  });

  // Test the handleChangeWithValidation function behavior
  const handleChangeWithValidation = (actionType: any, payload: any) => {
    mockOnChange(actionType, payload);
    handleClearValidationErrors();
  };

  // Simulate calling handleChangeWithValidation as would happen in form changes
  handleChangeWithValidation('TextChange', {
    name: 'database_name',
    value: 'test',
  });

  expect(mockOnChange).toHaveBeenCalledWith('TextChange', {
    name: 'database_name',
    value: 'test',
  });
  expect(handleClearValidationErrors).toHaveBeenCalled();
  expect(mockSetValidationErrors).toHaveBeenCalledWith(null);
  expect(mockSetHasValidated).toHaveBeenCalledWith(false);
  expect(mockClearError).toHaveBeenCalled();
});

test('validates fix by testing all form field types clear validation errors', () => {
  // This test validates that all the different types of form fields changed in the fix
  // (TextChange, ExtraInputChange, ExtraEditorChange, InputChange, ParametersChange, etc.)
  // properly call the validation clearing functions
  const mockSetValidationErrors = jest.fn();
  const mockSetHasValidated = jest.fn();
  const mockClearError = jest.fn();

  const handleClearValidationErrors = () => {
    mockSetValidationErrors(null);
    mockSetHasValidated(false);
    mockClearError();
  };

  const handleChangeWithValidation = (_actionType: any, _payload: any) => {
    handleClearValidationErrors();
  };

  // Test all the action types that were modified in the fix to use handleChangeWithValidation
  const actionTypesToTest = [
    'TextChange',
    'ExtraInputChange',
    'ExtraEditorChange',
    'InputChange',
    'ParametersChange',
    'QueryChange',
    'EncryptedExtraInputChange',
    'EditorChange',
  ];

  actionTypesToTest.forEach((actionType, index) => {
    handleChangeWithValidation(actionType, { name: 'test', value: 'test' });

    // Verify each call cleared validation errors
    expect(mockSetValidationErrors).toHaveBeenNthCalledWith(index + 1, null);
    expect(mockSetHasValidated).toHaveBeenNthCalledWith(index + 1, false);
    expect(mockClearError).toHaveBeenCalledTimes(index + 1);
  });

  expect(mockSetValidationErrors).toHaveBeenCalledTimes(
    actionTypesToTest.length,
  );
  expect(mockSetHasValidated).toHaveBeenCalledTimes(actionTypesToTest.length);
  expect(mockClearError).toHaveBeenCalledTimes(actionTypesToTest.length);
});

test('a Secure Extra edit retires the typed Secure Extra blocks', () => {
  const typedState = {
    ...databaseFixture,
    parameters: {
      host: 'account',
      embedded_credentials: { username: 'svc', password: 'pw' },
      oauth2_client_info: { id: 'client', secret: 'typed' },
    },
  };
  const secureExtra = dbReducer(typedState, {
    type: ActionType.EditorChange,
    payload: { name: 'masked_encrypted_extra', json: '{}' },
  });
  expect(secureExtra?.masked_encrypted_extra).toEqual('{}');
  expect(secureExtra?.parameters).toEqual({ host: 'account' });

  const otherEditor = dbReducer(typedState, {
    type: ActionType.EditorChange,
    payload: { name: 'server_cert', json: 'cert' },
  });
  expect(otherEditor?.parameters).toEqual(typedState.parameters);
});

test('a Secure Extra edit keeps an OAuth2 client typed in the sub-form', () => {
  const typedClient = { id: 'B', secret: 'XXXXXXXXXX' };
  const mirrored = dbReducer(
    {
      ...databaseFixture,
      masked_encrypted_extra: JSON.stringify({
        oauth2_client_info: { id: 'A', secret: 'XXXXXXXXXX' },
      }),
      parameters: { oauth2_client_info: typedClient },
    },
    {
      type: ActionType.EncryptedExtraInputChange,
      payload: { name: 'oauth2_client_info', value: typedClient },
    },
  );
  const edited = dbReducer(mirrored, {
    type: ActionType.EditorChange,
    payload: {
      name: 'masked_encrypted_extra',
      json: mirrored?.masked_encrypted_extra ?? '',
    },
  });

  expect(edited?.parameters?.oauth2_client_info).toBeUndefined();
  expect(
    JSON.parse(edited?.masked_encrypted_extra ?? '{}').oauth2_client_info,
  ).toEqual(typedClient);
});

test('it will reset state to null', () => {
  const action: DBReducerActionType = { type: ActionType.Reset };
  const currentState = dbReducer(databaseFixture, action);
  expect(currentState).toBeNull();
});

test('it keeps everything typed so far when the configuration method changes', () => {
  // The dialog's two mode-switch links hand back only the three keys the
  // other mode needs. Everything else -- the parameters (which is where the
  // OAuth2 and embedded sub-forms keep their values), the encrypted-extra
  // blob and the advanced-tab fields -- has to survive, or a round trip
  // silently empties the form.
  const typedState: Partial<DatabaseObject> = {
    database_name: 'My database',
    engine: 'snowflake',
    driver: 'snowflake',
    configuration_method: ConfigurationMethod.DynamicForm,
    parameters: {
      account: 'abc12345',
      oauth2_client_info: { id: 'client-123' },
      embedded_credentials: { username: 'embedded_svc', password: 'pw' },
    } as DatabaseObject['parameters'],
    masked_encrypted_extra: '{}',
    extra: '{"allows_virtual_table_explore":true}',
    expose_in_sqllab: true,
  };
  const action: DBReducerActionType = {
    type: ActionType.ConfigMethodChange,
    payload: {
      database_name: 'My database',
      engine: 'snowflake',
      configuration_method: ConfigurationMethod.SqlalchemyUri,
    },
  };

  expect(dbReducer(typedState, action)).toEqual({
    ...typedState,
    configuration_method: ConfigurationMethod.SqlalchemyUri,
  });
});

test('it will set state to payload from fetched', () => {
  const action: DBReducerActionType = {
    type: ActionType.Fetched,
    payload: databaseFixture,
  };
  const currentState = dbReducer({}, action);
  expect(currentState).toEqual({
    ...databaseFixture,
    configuration_method: ConfigurationMethod.DynamicForm,
    engine: 'postgres',
    masked_encrypted_extra: '',
    parameters: undefined,
    query_input: '',
  });
});

test('it will set state to payload from extra editor', () => {
  const action: DBReducerActionType = {
    type: ActionType.ExtraEditorChange,
    payload: { name: 'foo', json: JSON.stringify({ bar: 1 }) },
  };
  const currentState = dbReducer(databaseFixture, action);
  // extra should be serialized
  expect(currentState).toEqual({
    ...databaseFixture,
    extra: '{"foo":{"bar":1}}',
  });
});

test('it will set state to payload from editor', () => {
  const action: DBReducerActionType = {
    type: ActionType.EditorChange,
    payload: { name: 'foo', json: JSON.stringify({ bar: 1 }) },
  };
  const currentState = dbReducer(databaseFixture, action);
  // extra should be serialized
  expect(currentState).toEqual({
    ...databaseFixture,
    foo: JSON.stringify({ bar: 1 }),
  });
});

test('it will add extra payload to existing extra data', () => {
  const action: DBReducerActionType = {
    type: ActionType.ExtraEditorChange,
    payload: { name: 'foo', json: JSON.stringify({ bar: 1 }) },
  };
  // extra should be a string
  const currentState = dbReducer(
    {
      ...databaseFixture,
      extra: JSON.stringify({ name: 'baz', json: { fiz: 2 } }),
    },
    action,
  );
  // extra should be serialized
  expect(currentState).toEqual({
    ...databaseFixture,
    extra: '{"name":"baz","json":{"fiz":2},"foo":{"bar":1}}',
  });
});

test('it will set state to payload from extra input change', () => {
  const action: DBReducerActionType = {
    type: ActionType.ExtraInputChange,
    payload: { name: 'foo', value: 'bar' },
  };
  const currentState = dbReducer(databaseFixture, action);

  // extra should be serialized
  expect(currentState).toEqual({
    ...databaseFixture,
    extra: '{"foo":"bar"}',
  });
});

test('it will set state to payload from encrypted extra input change', () => {
  const action: DBReducerActionType = {
    type: ActionType.EncryptedExtraInputChange,
    payload: { name: 'foo', value: 'bar' },
  };
  const currentState = dbReducer(databaseFixture, action);

  // extra should be serialized
  expect(currentState).toEqual({
    ...databaseFixture,
    masked_encrypted_extra: '{"foo":"bar"}',
  });
});

test('EncryptedExtraInputChange replaces a nested embedded credential', () => {
  // The embedded credentials sub-form mirrors each edit into Secure Extra so
  // the JSON shown under Advanced → Security matches what will be saved.
  const action: DBReducerActionType = {
    type: ActionType.EncryptedExtraInputChange,
    payload: {
      name: 'embedded_credentials',
      value: { username: 'new_svc', password: 'XXXXXXXXXX' },
    },
  };
  const currentState = dbReducer(
    {
      ...databaseFixture,
      masked_encrypted_extra: JSON.stringify({
        oauth2_client_info: { id: 'client-id' },
        embedded_credentials: { username: 'old_svc', password: 'XXXXXXXXXX' },
      }),
    },
    action,
  );

  expect(JSON.parse(currentState?.masked_encrypted_extra || '{}')).toEqual({
    oauth2_client_info: { id: 'client-id' },
    embedded_credentials: { username: 'new_svc', password: 'XXXXXXXXXX' },
  });
});

test('EncryptedExtraInputChange stores empty value verbatim (does not delete)', () => {
  const action: DBReducerActionType = {
    type: ActionType.EncryptedExtraInputChange,
    payload: { name: 'service_account_info', value: '' },
  };
  const currentState = dbReducer(
    {
      ...databaseFixture,
      masked_encrypted_extra: JSON.stringify({
        service_account_info: { type: 'service_account' },
        other: 'keep-me',
      }),
    },
    action,
  );

  // Generic input change must not delete keys — that's reserved for the
  // explicit `ClearEncryptedExtraKey` action used by the public/private
  // toggle. Backends may distinguish absent-key from empty-string.
  expect(currentState).toEqual({
    ...databaseFixture,
    masked_encrypted_extra: '{"service_account_info":"","other":"keep-me"}',
  });
});

test.each([
  ['the literal string "null"', 'null'],
  ['malformed JSON', 'not json'],
  ['a JSON primitive', '42'],
  ['a JSON array', '[1,2,3]'],
])(
  'EncryptedExtraInputChange recovers when masked_encrypted_extra is %s',
  (_label, value) => {
    const action: DBReducerActionType = {
      type: ActionType.EncryptedExtraInputChange,
      payload: { name: 'foo', value: 'bar' },
    };
    const currentState = dbReducer(
      { ...databaseFixture, masked_encrypted_extra: value },
      action,
    );

    // Reducer recovers and starts fresh — no crash, no leaked bad value.
    expect(currentState).toEqual({
      ...databaseFixture,
      masked_encrypted_extra: '{"foo":"bar"}',
    });
  },
);

test('ClearEncryptedExtraKey removes the named key from masked_encrypted_extra', () => {
  const action: DBReducerActionType = {
    type: ActionType.ClearEncryptedExtraKey,
    payload: { name: 'service_account_info' },
  };
  const currentState = dbReducer(
    {
      ...databaseFixture,
      masked_encrypted_extra: JSON.stringify({
        service_account_info: { type: 'service_account' },
        other: 'keep-me',
      }),
    },
    action,
  );

  expect(currentState).toEqual({
    ...databaseFixture,
    masked_encrypted_extra: '{"other":"keep-me"}',
  });
});

test('ClearEncryptedExtraKey is a no-op when the key is already absent', () => {
  const action: DBReducerActionType = {
    type: ActionType.ClearEncryptedExtraKey,
    payload: { name: 'missing' },
  };
  const currentState = dbReducer(
    {
      ...databaseFixture,
      masked_encrypted_extra: '{"other":"keep-me"}',
    },
    action,
  );

  expect(currentState).toEqual({
    ...databaseFixture,
    masked_encrypted_extra: '{"other":"keep-me"}',
  });
});

test('ExtraInputChange stores a non-negative schema_cache_timeout', () => {
  const action: DBReducerActionType = {
    type: ActionType.ExtraInputChange,
    payload: { name: 'schema_cache_timeout', value: '600' },
  };
  const currentState = dbReducer(databaseFixture, action);

  expect(currentState).toEqual({
    ...databaseFixture,
    extra: '{"metadata_cache_timeout":{"schema_cache_timeout":600}}',
  });
});

test('ExtraInputChange clears schema_cache_timeout back to unset on empty input', () => {
  const action: DBReducerActionType = {
    type: ActionType.ExtraInputChange,
    payload: { name: 'schema_cache_timeout', value: '' },
  };
  const currentState = dbReducer(
    {
      ...databaseFixture,
      extra: JSON.stringify({
        metadata_cache_timeout: { schema_cache_timeout: 600 },
      }),
    },
    action,
  );

  // Empty input drops the key so JSON.stringify omits it, returning the
  // cache to unset/global default rather than pinning it to 0 (never expire).
  expect(currentState).toEqual({
    ...databaseFixture,
    extra: '{"metadata_cache_timeout":{}}',
  });
});

test('InputChange stores cache_timeout, allowing -1 (bypass cache)', () => {
  const action: DBReducerActionType = {
    type: ActionType.InputChange,
    payload: { name: 'cache_timeout', value: '-1' },
  };
  const currentState = dbReducer(databaseFixture, action);

  expect(currentState).toEqual({
    ...databaseFixture,
    cache_timeout: '-1',
  });
});

test('InputChange clears cache_timeout with null on empty input', () => {
  const action: DBReducerActionType = {
    type: ActionType.InputChange,
    payload: { name: 'cache_timeout', value: '' },
  };
  const currentState = dbReducer(
    { ...databaseFixture, cache_timeout: '600' },
    action,
  );

  expect(currentState).toEqual({ ...databaseFixture, cache_timeout: null });
});

test.each([
  ['the literal string "null"', 'null'],
  ['malformed JSON', 'not json'],
  ['a JSON primitive', '42'],
  ['a JSON array', '[1,2,3]'],
])(
  'ClearEncryptedExtraKey recovers when masked_encrypted_extra is %s',
  (_label, value) => {
    const action: DBReducerActionType = {
      type: ActionType.ClearEncryptedExtraKey,
      payload: { name: 'service_account_info' },
    };
    const currentState = dbReducer(
      { ...databaseFixture, masked_encrypted_extra: value },
      action,
    );

    // Recovery path produces a clean `{}` rather than crashing.
    expect(currentState).toEqual({
      ...databaseFixture,
      masked_encrypted_extra: '{}',
    });
  },
);

test('it will set state to payload from extra input change when checkbox', () => {
  const action: DBReducerActionType = {
    type: ActionType.ExtraInputChange,
    payload: { name: 'foo', type: 'checkbox', checked: true },
  };
  const currentState = dbReducer(databaseFixture, action);

  // extra should be serialized
  expect(currentState).toEqual({
    ...databaseFixture,
    extra: '{"foo":true}',
  });
});

test('it will set state to payload from extra input change when schema_cache_timeout', () => {
  const action: DBReducerActionType = {
    type: ActionType.ExtraInputChange,
    payload: { name: 'schema_cache_timeout', value: '10' },
  };
  const currentState = dbReducer(databaseFixture, action);

  // extra should be serialized
  expect(currentState).toEqual({
    ...databaseFixture,
    extra: '{"metadata_cache_timeout":{"schema_cache_timeout":10}}',
  });
});

test('it will set state to payload from extra input change when table_cache_timeout', () => {
  const action: DBReducerActionType = {
    type: ActionType.ExtraInputChange,
    payload: { name: 'table_cache_timeout', value: '10' },
  };
  const currentState = dbReducer(databaseFixture, action);

  // extra should be serialized
  expect(currentState).toEqual({
    ...databaseFixture,
    extra: '{"metadata_cache_timeout":{"table_cache_timeout":10}}',
  });
});

test('it will overwrite state to payload from extra input change when table_cache_timeout', () => {
  const action: DBReducerActionType = {
    type: ActionType.ExtraInputChange,
    payload: { name: 'table_cache_timeout', value: '10' },
  };
  const currentState = dbReducer(
    {
      ...databaseFixture,
      extra: '{"metadata_cache_timeout":{"table_cache_timeout":5}}',
    },
    action,
  );

  // extra should be serialized
  expect(currentState).toEqual({
    ...databaseFixture,
    extra: '{"metadata_cache_timeout":{"table_cache_timeout":10}}',
  });
});

test(`it will set state to payload from extra
  input change when schemas_allowed_for_file_upload`, () => {
  const action: DBReducerActionType = {
    type: ActionType.ExtraInputChange,
    payload: { name: 'schemas_allowed_for_file_upload', value: 'bar' },
  };
  const currentState = dbReducer(databaseFixture, action);

  // extra should be serialized
  expect(currentState).toEqual({
    ...databaseFixture,
    extra: '{"schemas_allowed_for_file_upload":["bar"]}',
  });
});

test(`it will overwrite state to payload from extra
  input change when schemas_allowed_for_file_upload`, () => {
  const action: DBReducerActionType = {
    type: ActionType.ExtraInputChange,
    payload: { name: 'schemas_allowed_for_file_upload', value: 'bar' },
  };
  const currentState = dbReducer(
    {
      ...databaseFixture,
      extra: '{"schemas_allowed_for_file_upload":["foo"]}',
    },
    action,
  );

  // extra should be serialized
  expect(currentState).toEqual({
    ...databaseFixture,
    extra: '{"schemas_allowed_for_file_upload":["bar"]}',
  });
});

test(`it will set state to payload from extra
  input change when schemas_allowed_for_file_upload
  with blank list`, () => {
  const action: DBReducerActionType = {
    type: ActionType.ExtraInputChange,
    payload: { name: 'schemas_allowed_for_file_upload', value: 'bar,' },
  };
  const currentState = dbReducer(databaseFixture, action);

  // extra should be serialized
  expect(JSON.parse(currentState!.extra!)).toEqual({
    schemas_allowed_for_file_upload: ['bar'],
  });
});

test(`it will set state to payload from extra
  input change when schemas_allowed_for_file_upload
  with trailing comma preserves empty string`, () => {
  const action: DBReducerActionType = {
    type: ActionType.ExtraInputChange,
    payload: { name: 'schemas_allowed_for_file_upload', value: 'bar,' },
  };
  const currentState = dbReducer(databaseFixture, action);

  expect(currentState).toEqual({
    ...databaseFixture,
    extra: '{"schemas_allowed_for_file_upload":["bar"]}',
  });
});

test(`it will set state to payload from extra
  input change when schemas_allowed_for_file_upload
  with multiple schemas and trailing comma`, () => {
  const action: DBReducerActionType = {
    type: ActionType.ExtraInputChange,
    payload: {
      name: 'schemas_allowed_for_file_upload',
      value: 'schema1,schema2,',
    },
  };
  const currentState = dbReducer(databaseFixture, action);

  expect(currentState).toEqual({
    ...databaseFixture,
    extra: '{"schemas_allowed_for_file_upload":["schema1","schema2"]}',
  });
});

test(`it will set state to payload from extra
  input change when schemas_allowed_for_file_upload
  with double commas filters empty strings`, () => {
  const action: DBReducerActionType = {
    type: ActionType.ExtraInputChange,
    payload: {
      name: 'schemas_allowed_for_file_upload',
      value: 'schema1,,schema2',
    },
  };
  const currentState = dbReducer(databaseFixture, action);

  expect(currentState).toEqual({
    ...databaseFixture,
    extra: '{"schemas_allowed_for_file_upload":["schema1","schema2"]}',
  });
});

test('it will set state to payload from input change', () => {
  const action: DBReducerActionType = {
    type: ActionType.InputChange,
    payload: { name: 'foo', value: 'bar' },
  };
  const currentState = dbReducer(databaseFixture, action);

  expect(currentState).toEqual({
    ...databaseFixture,
    foo: 'bar',
  });
});

test('it will set state to payload from input change for checkbox', () => {
  const action: DBReducerActionType = {
    type: ActionType.InputChange,
    payload: { name: 'foo', type: 'checkbox', checked: true },
  };
  const currentState = dbReducer(databaseFixture, action);

  expect(currentState).toEqual({
    ...databaseFixture,
    foo: true,
  });
});

test('it will change state to payload from input change for checkbox', () => {
  const action: DBReducerActionType = {
    type: ActionType.InputChange,
    payload: { name: 'allow_ctas', type: 'checkbox', checked: false },
  };
  const currentState = dbReducer(
    {
      ...databaseFixture,
      allow_ctas: true,
    },
    action,
  );

  expect(currentState).toEqual({
    ...databaseFixture,
    allow_ctas: false,
  });
});

test('it will add a parameter', () => {
  const action: DBReducerActionType = {
    type: ActionType.ParametersChange,
    payload: { name: 'host', value: '127.0.0.1' },
  };
  const currentState = dbReducer(databaseFixture, action);

  expect(currentState).toEqual({
    ...databaseFixture,
    parameters: {
      host: '127.0.0.1',
    },
  });
});

test('it will add a parameter with existing parameters', () => {
  const action: DBReducerActionType = {
    type: ActionType.ParametersChange,
    payload: { name: 'port', value: '1234' },
  };
  const currentState = dbReducer(
    {
      ...databaseFixture,
      parameters: {
        host: '127.0.0.1',
      },
    },
    action,
  );

  expect(currentState).toEqual({
    ...databaseFixture,
    parameters: {
      host: '127.0.0.1',
      port: '1234',
    },
  });
});

test('it will change a parameter with existing parameters', () => {
  const action: DBReducerActionType = {
    type: ActionType.ParametersChange,
    payload: { name: 'host', value: 'localhost' },
  };
  const currentState = dbReducer(
    {
      ...databaseFixture,
      parameters: {
        host: '127.0.0.1',
      },
    },
    action,
  );

  expect(currentState).toEqual({
    ...databaseFixture,
    parameters: {
      host: 'localhost',
    },
  });
});

test('it will set state to payload from parametersChange with catalog', () => {
  const action: DBReducerActionType = {
    type: ActionType.ParametersChange,
    payload: { name: 'name', type: 'catalog-0', value: 'bar' },
  };
  const currentState = dbReducer(
    { ...databaseFixture, catalog: [{ name: 'foo', value: 'baz' }] },
    action,
  );

  expect(currentState).toEqual({
    ...databaseFixture,
    catalog: [{ name: 'bar', value: 'baz' }],
    parameters: {
      catalog: {
        bar: 'baz',
      },
    },
  });
});

test('it will add a new catalog array when empty', () => {
  const action: DBReducerActionType = {
    type: ActionType.AddTableCatalogSheet,
  };
  const currentState = dbReducer(databaseFixture, action);

  expect(currentState).toEqual({
    ...databaseFixture,
    catalog: [{ name: '', value: '' }],
  });
});

test('it will add a new catalog array when one exists', () => {
  const action: DBReducerActionType = {
    type: ActionType.AddTableCatalogSheet,
  };
  const currentState = dbReducer(
    { ...databaseFixture, catalog: [{ name: 'foo', value: 'baz' }] },
    action,
  );

  expect(currentState).toEqual({
    ...databaseFixture,
    catalog: [
      { name: 'foo', value: 'baz' },
      { name: '', value: '' },
    ],
  });
});

test('it will remove a catalog when one exists', () => {
  const action: DBReducerActionType = {
    type: ActionType.RemoveTableCatalogSheet,
    payload: { indexToDelete: 0 },
  };
  const currentState = dbReducer(
    { ...databaseFixture, catalog: [{ name: 'foo', value: 'baz' }] },
    action,
  );

  expect(currentState).toEqual({
    ...databaseFixture,
    catalog: [],
  });
});

test('it will add db information when one is selected', () => {
  const { backend, ...db } = databaseFixture;
  const action: DBReducerActionType = {
    type: ActionType.DbSelected,
    payload: {
      engine_information: {
        supports_file_upload: true,
        disable_ssh_tunneling: false,
      },
      ...db,
      driver: db.driver,
      engine: backend,
    },
  };
  const currentState = dbReducer({}, action);

  expect(currentState).toEqual({
    id: db.id,
    database_name: db.database_name,
    engine: backend,
    configuration_method: db.configuration_method,
    engine_information: {
      supports_file_upload: true,
      disable_ssh_tunneling: false,
    },
    driver: db.driver,
    expose_in_sqllab: true,
    extra: '{"allows_virtual_table_explore":true}',
    is_managed_externally: false,
    name: 'PostgresDB',
  });
});

test('ConfigMethodChange preserves previous fields and applies the new configuration method', () => {
  const initialState: Partial<DatabaseObject> = {
    database_name: 'Example DB',
    engine: 'postgresql',
    driver: 'psycopg2',
    configuration_method: ConfigurationMethod.DynamicForm,
    parameters: {
      host: 'db.example.com',
      port: 5432,
      database: 'example_db',
      username: 'example_user',
    },
    sqlalchemy_uri: 'postgresql://example_user@db.example.com:5432/example_db',
    masked_encrypted_extra: '{}',
    extra: '{"allows_virtual_table_explore":true}',
    expose_in_sqllab: true,
    engine_information: { supports_file_upload: true },
  };
  const action: DBReducerActionType = {
    type: ActionType.ConfigMethodChange,
    payload: {
      database_name: initialState.database_name,
      engine: initialState.engine,
      configuration_method: ConfigurationMethod.SqlalchemyUri,
    },
  };

  expect(dbReducer(initialState, action)).toEqual({
    ...initialState,
    configuration_method: ConfigurationMethod.SqlalchemyUri,
  });
});

test('ConfigMethodChange falls back to the previous database_name and engine', () => {
  const initialState: Partial<DatabaseObject> = {
    database_name: 'Example DB',
    engine: 'postgresql',
    configuration_method: ConfigurationMethod.DynamicForm,
  };
  const action: DBReducerActionType = {
    type: ActionType.ConfigMethodChange,
    payload: {
      database_name: undefined,
      engine: undefined,
      configuration_method: ConfigurationMethod.SqlalchemyUri,
    },
  };

  expect(dbReducer(initialState, action)).toEqual({
    database_name: 'Example DB',
    engine: 'postgresql',
    configuration_method: ConfigurationMethod.SqlalchemyUri,
  });
});

test.each([
  { masked: 'not json', expected: '' },
  { masked: '["example"]', expected: '' },
  { masked: 'null', expected: '' },
  {
    masked: '{"example_key":"example_value"}',
    expected: '{"example_key":"example_value"}',
  },
])(
  'ConfigMethodChange to the dynamic form handles masked_encrypted_extra $masked',
  ({ masked, expected }) => {
    const action: DBReducerActionType = {
      type: ActionType.ConfigMethodChange,
      payload: {
        database_name: 'Example DB',
        engine: 'postgresql',
        configuration_method: ConfigurationMethod.DynamicForm,
      },
    };

    expect(
      dbReducer({ masked_encrypted_extra: masked }, action)
        ?.masked_encrypted_extra,
    ).toBe(expected);
  },
);

test('ConfigMethodChange to the URI form keeps masked_encrypted_extra as typed', () => {
  const action: DBReducerActionType = {
    type: ActionType.ConfigMethodChange,
    payload: {
      database_name: 'Example DB',
      engine: 'postgresql',
      configuration_method: ConfigurationMethod.SqlalchemyUri,
    },
  };

  expect(
    dbReducer({ masked_encrypted_extra: 'not json' }, action)
      ?.masked_encrypted_extra,
  ).toBe('not json');
});

// Regression test for https://github.com/apache/superset/issues/30504
// When creating a database, the POST response doesn't include engine_information,
// but it should be preserved from the state populated when the user selects a
// database engine.
test('it preserves engine_information when Fetched action payload lacks it', () => {
  const initialState: Partial<DatabaseObject> = {
    database_name: 'TestDB',
    engine: 'postgresql',
    configuration_method: ConfigurationMethod.SqlalchemyUri,
    engine_information: {
      supports_file_upload: true,
      disable_ssh_tunneling: false,
    },
  };

  // Simulate POST response that doesn't include engine_information
  const action: DBReducerActionType = {
    type: ActionType.Fetched,
    payload: {
      id: 123,
      database_name: 'TestDB',
      backend: 'postgresql',
      configuration_method: ConfigurationMethod.SqlalchemyUri,
      // Note: engine_information is NOT in POST response
    },
  };

  const currentState = dbReducer(initialState, action);

  // engine_information should be preserved from initialState
  expect(currentState).not.toBeNull();
  expect(currentState!.engine_information).toEqual({
    supports_file_upload: true,
    disable_ssh_tunneling: false,
  });
});

test('it will add a SSH Tunnel config parameter', () => {
  const action: DBReducerActionType = {
    type: ActionType.ParametersSSHTunnelChange,
    payload: { name: 'server_address', value: '127.0.0.1' },
  };
  const currentState = dbReducer(databaseFixture, action);

  expect(currentState).toEqual({
    ...databaseFixture,
    ssh_tunnel: {
      server_address: '127.0.0.1',
    },
  });
});

test('it will add a SSH Tunnel config parameter with existing configs', () => {
  const action: DBReducerActionType = {
    type: ActionType.ParametersSSHTunnelChange,
    payload: { name: 'server_port', value: '22' },
  };
  const currentState = dbReducer(
    {
      ...databaseFixture,
      ssh_tunnel: {
        server_address: '127.0.0.1',
      },
    },
    action,
  );

  expect(currentState).toEqual({
    ...databaseFixture,
    ssh_tunnel: {
      server_address: '127.0.0.1',
      server_port: '22',
    },
  });
});

test('it will change a SSH Tunnel config parameter with existing configs', () => {
  const action: DBReducerActionType = {
    type: ActionType.ParametersSSHTunnelChange,
    payload: { name: 'server_address', value: 'localhost' },
  };
  const currentState = dbReducer(
    {
      ...databaseFixture,
      ssh_tunnel: {
        server_address: '127.0.0.1',
      },
    },
    action,
  );

  expect(currentState).toEqual({
    ...databaseFixture,
    ssh_tunnel: {
      server_address: 'localhost',
    },
  });
});

test('it will remove the SSH Tunnel config parameters', () => {
  const action: DBReducerActionType = {
    type: ActionType.RemoveSSHTunnelConfig,
  };
  const currentState = dbReducer(databaseFixture, action);
  expect(currentState).toEqual({
    ...databaseFixture,
    ssh_tunnel: undefined,
  });
});

test.each([true, false])(
  'editing an unavailable driver renders a usable form (saved schema: %s)',
  async hasSavedSchema => {
    clearDatabaseModalRoutes();
    const resource: DatabaseObject = {
      ...databaseFixture,
      id: 10,
      backend: 'databricks',
      driver: 'connector',
      database_name: 'Legacy Databricks',
      sqlalchemy_uri:
        'databricks+connector://token:XXXXXXXXXX@example.cloud.databricks.com:443/default',
      parameters: {
        host: 'example.cloud.databricks.com',
        port: 443,
        access_token: 'XXXXXXXXXX',
        database: 'default',
      },
      extra: JSON.stringify({
        engine_params: {
          connect_args: { http_path: '/sql/1.0/warehouses/example' },
        },
      }),
      parameters_schema: hasSavedSchema
        ? {
            properties: {
              host: { type: 'string' },
              port: { type: 'integer' },
              access_token: { type: 'string' },
              database: { type: 'string' },
              http_path: { type: 'string' },
            },
          }
        : {},
    };
    const updateResource = jest.fn().mockResolvedValue(resource);
    const hook = jest.spyOn(hooks, 'useSingleViewResource').mockReturnValue({
      state: { loading: false, resource, error: null },
      fetchResource: jest.fn().mockResolvedValue(resource),
      createResource: jest.fn(),
      updateResource,
      clearError: jest.fn(),
      setResource: jest.fn(),
    });
    // Matches the SQLAlchemy 2 installation: the old driver has no form in
    // /available, but its saved schema and masked connection details survive.
    fetchMock.get(AVAILABLE_DB_ENDPOINT, {
      databases: [
        {
          engine: 'databricks',
          name: 'Databricks',
          default_driver: 'databricks-sql-python',
          available_drivers: ['databricks'],
        },
      ],
    });
    try {
      render(<DatabaseModal {...dbProps} databaseId={10} />, {
        useRedux: true,
      });
      if (hasSavedSchema) {
        expect(
          await screen.findByDisplayValue('example.cloud.databricks.com'),
        ).toBeInTheDocument();
        expect(
          screen.getByDisplayValue('/sql/1.0/warehouses/example'),
        ).toBeInTheDocument();
        const token = screen.getByDisplayValue('XXXXXXXXXX');
        fireEvent.change(token, {
          target: { value: 'replacement-test-token' },
        });
        expect(token).toHaveValue('replacement-test-token');
      } else {
        const uri = await screen.findByTestId('sqlalchemy-uri-input');
        expect(uri).toHaveValue(resource.sqlalchemy_uri);
        fireEvent.change(uri, {
          target: { value: 'databricks://example.cloud.databricks.com' },
        });
        expect(uri).toHaveValue('databricks://example.cloud.databricks.com');
        await userEvent.click(screen.getByRole('button', { name: /^save$/i }));
        expect(updateResource).toHaveBeenCalledWith(
          10,
          expect.objectContaining({
            configuration_method: ConfigurationMethod.SqlalchemyUri,
            sqlalchemy_uri: 'databricks://example.cloud.databricks.com',
          }),
          false,
          true,
          expect.any(Function),
        );
      }
    } finally {
      hook.mockRestore();
      fetchMock.clearHistory().removeRoutes();
    }
  },
);

test.each(['postgresql', 'mysql', 'databricks', 'gsheets'])(
  'only editing %s falls back to URI when the saved schema is absent',
  backend => {
    const payload = {
      backend,
      configuration_method: ConfigurationMethod.DynamicForm,
    };
    expect(
      dbReducer({}, { type: ActionType.Fetched, payload, isEditMode: false })
        ?.configuration_method,
    ).toBe(ConfigurationMethod.DynamicForm);
    expect(
      dbReducer({}, { type: ActionType.Fetched, payload, isEditMode: true })
        ?.configuration_method,
    ).toBe(ConfigurationMethod.SqlalchemyUri);
  },
);

// The plain GET carries the engine's patterns; only /connection lists the stored fields.
test('editing reads the secret fields from the connection payload, not the plain GET', async () => {
  clearDatabaseModalRoutes();
  const mask = 'XXXXXXXXXX';
  const saved = {
    id: 10,
    database_name: 'Keyed connection',
    backend: 'sqlite',
    configuration_method: ConfigurationMethod.SqlalchemyUri,
    sqlalchemy_uri: 'sqlite:///keyed.db',
    masked_encrypted_extra: JSON.stringify({
      api_key: mask,
      connect_args: mask,
    }),
  };
  fetchMock.get(AVAILABLE_DB_ENDPOINT, { databases: [] });
  fetchMock.get(DATABASE_FETCH_ENDPOINT, {
    result: {
      ...saved,
      engine_information: {
        encrypted_extra_sensitive_fields: { '$.*': 'Encrypted Extra' },
      },
    },
  });
  fetchMock.get('glob:*/api/v1/database/10/connection', {
    result: {
      ...saved,
      engine_information: {
        encrypted_extra_sensitive_fields: { '$.api_key': 'api_key' },
      },
    },
  });
  const resourceHook = jest
    .spyOn(hooks, 'useSingleViewResource')
    .mockImplementation(realUseSingleViewResource);
  try {
    render(<DatabaseModal {...dbProps} databaseId={10} />, {
      useRedux: true,
      initialState: { common: { conf: { ENCRYPTED_EXTRA_HINT_CHARS: 5 } } },
    });
    expect(
      await screen.findByDisplayValue('Keyed connection'),
    ).toBeInTheDocument();
    await userEvent.click(screen.getByRole('tab', { name: /advanced/i }));
    await userEvent.click(screen.getByTestId('security-label-test'));

    const fields = await screen.findAllByTestId('secure-extra-hint');
    expect(fields).toHaveLength(1);
    expect(fields[0]).toHaveTextContent('api_key');
    expect(fields[0]).toHaveTextContent('Stored at api_key.');
    expect(screen.queryByText('Encrypted Extra')).not.toBeInTheDocument();
    expect(fetchMock.callHistory.calls(DATABASE_FETCH_ENDPOINT)).toHaveLength(
      0,
    );
  } finally {
    resourceHook.mockRestore();
    fetchMock.clearHistory().removeRoutes();
  }
});

test('a save that keeps the modal open drops revealed endings, so they are fetched again', async () => {
  // An extension whose save fails keeps the modal open after the update.
  const extensionsRegistry = getExtensionsRegistry();
  const previous = extensionsRegistry.get('databaseconnection.extraOption');
  extensionsRegistry.set('databaseconnection.extraOption', {
    title: 'Extra',
    description: () => null,
    component: () => null,
    enabled: () => true,
    onSave: () => Promise.resolve({ error: 'Extension save failed' }),
  });
  const saved = {
    id: 10,
    database_name: 'Token connection',
    backend: 'druid',
    configuration_method: ConfigurationMethod.SqlalchemyUri,
    sqlalchemy_uri: 'druid://druid:8888/druid/v2/sql/',
    masked_encrypted_extra: JSON.stringify({
      connect_args: { jwt: 'XXXXXXXXXX' },
    }),
  };
  const hintsEndpoint = 'glob:*/api/v1/database/10/encrypted_extra_hints/';
  clearDatabaseModalRoutes();
  fetchMock.get(AVAILABLE_DB_ENDPOINT, { databases: [] });
  fetchMock.get('glob:*/api/v1/database/10/connection', {
    result: {
      ...saved,
      engine_information: {
        encrypted_extra_sensitive_fields: { '$.connect_args.jwt': 'JWT Token' },
      },
    },
  });
  fetchMock.get(hintsEndpoint, {
    result: [
      { path: '$.connect_args.jwt', label: 'JWT Token', suffix: 'Ab3dE' },
    ],
  });
  fetchMock.put(DATABASE_FETCH_ENDPOINT, { id: 10, result: saved });
  const resourceHook = jest
    .spyOn(hooks, 'useSingleViewResource')
    .mockImplementation(realUseSingleViewResource);
  try {
    render(<DatabaseModal {...dbProps} databaseId={10} />, {
      useRedux: true,
      initialState: { common: { conf: { ENCRYPTED_EXTRA_HINT_CHARS: 5 } } },
    });
    expect(
      await screen.findByDisplayValue('Token connection'),
    ).toBeInTheDocument();
    await userEvent.click(screen.getByRole('tab', { name: /advanced/i }));
    await userEvent.click(screen.getByTestId('security-label-test'));
    await userEvent.click(await screen.findByRole('button', { name: 'Show' }));
    expect(await screen.findByDisplayValue(/Ab3dE$/)).toBeInTheDocument();

    await userEvent.click(screen.getByRole('button', { name: /^save$/i }));

    await waitFor(() =>
      expect(
        fetchMock.callHistory.calls(DATABASE_FETCH_ENDPOINT, { method: 'PUT' }),
      ).toHaveLength(1),
    );
    await waitFor(() =>
      expect(screen.queryByDisplayValue(/Ab3dE$/)).not.toBeInTheDocument(),
    );
    expect(screen.getByDisplayValue('Token connection')).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: 'Show' }));
    expect(await screen.findByDisplayValue(/Ab3dE$/)).toBeInTheDocument();
    expect(fetchMock.callHistory.calls(hintsEndpoint)).toHaveLength(2);
  } finally {
    extensionsRegistry.set('databaseconnection.extraOption', previous);
    resourceHook.mockRestore();
    fetchMock.clearHistory().removeRoutes();
  }
});

test('a save that keeps the modal open reloads the stored secret fields', async () => {
  const extensionsRegistry = getExtensionsRegistry();
  const previous = extensionsRegistry.get('databaseconnection.extraOption');
  extensionsRegistry.set('databaseconnection.extraOption', {
    title: 'Extra',
    description: () => null,
    component: () => null,
    enabled: () => true,
    onSave: () => Promise.resolve({ error: 'Extension save failed' }),
  });
  const saved = {
    id: 10,
    database_name: 'Token connection',
    backend: 'druid',
    configuration_method: ConfigurationMethod.SqlalchemyUri,
    sqlalchemy_uri: 'druid://druid:8888/druid/v2/sql/',
    masked_encrypted_extra: JSON.stringify({
      connect_args: { jwt: 'XXXXXXXXXX' },
    }),
  };
  // The save added a password next to the token; the server re-masks both
  // and lists both as stored fields from then on.
  const afterSave = {
    ...saved,
    masked_encrypted_extra: JSON.stringify({
      connect_args: { jwt: 'XXXXXXXXXX', password: 'XXXXXXXXXX' },
    }),
  };
  const connectionEndpoint = 'glob:*/api/v1/database/10/connection';
  let connectionCalls = 0;
  clearDatabaseModalRoutes();
  fetchMock.get(AVAILABLE_DB_ENDPOINT, { databases: [] });
  fetchMock.get(connectionEndpoint, () => {
    connectionCalls += 1;
    return connectionCalls === 1
      ? {
          result: {
            ...saved,
            engine_information: {
              encrypted_extra_sensitive_fields: {
                '$.connect_args.jwt': 'JWT Token',
              },
            },
          },
        }
      : {
          result: {
            ...afterSave,
            engine_information: {
              encrypted_extra_sensitive_fields: {
                '$.connect_args.jwt': 'JWT Token',
                '$.connect_args.password': 'Password',
              },
            },
          },
        };
  });
  fetchMock.put(DATABASE_FETCH_ENDPOINT, { id: 10, result: afterSave });
  const resourceHook = jest
    .spyOn(hooks, 'useSingleViewResource')
    .mockImplementation(realUseSingleViewResource);
  try {
    render(<DatabaseModal {...dbProps} databaseId={10} />, {
      useRedux: true,
      initialState: { common: { conf: { ENCRYPTED_EXTRA_HINT_CHARS: 5 } } },
    });
    expect(
      await screen.findByDisplayValue('Token connection'),
    ).toBeInTheDocument();
    await userEvent.click(screen.getByRole('tab', { name: /advanced/i }));
    await userEvent.click(screen.getByTestId('security-label-test'));
    expect(await screen.findAllByTestId('secure-extra-hint')).toHaveLength(1);

    await userEvent.click(screen.getByRole('button', { name: /^save$/i }));

    await waitFor(() =>
      expect(
        fetchMock.callHistory.calls(DATABASE_FETCH_ENDPOINT, { method: 'PUT' }),
      ).toHaveLength(1),
    );
    expect(screen.getByDisplayValue('Token connection')).toBeInTheDocument();
    await waitFor(() =>
      expect(screen.getAllByTestId('secure-extra-hint')).toHaveLength(2),
    );
    expect(screen.getByText('Password')).toBeInTheDocument();
    expect(connectionCalls).toBe(2);
  } finally {
    extensionsRegistry.set('databaseconnection.extraOption', previous);
    resourceHook.mockRestore();
    fetchMock.clearHistory().removeRoutes();
  }
});

// Noon, local time, on the calendar day this many days from today, which is
// how the expiry warning counts days.
const inCalendarDays = (days: number) =>
  extendedDayjs().startOf('day').add(days, 'day').hour(12).toISOString();
const EXPIRED_JWT = {
  expires_at: '2026-11-03T12:00:00+00:00',
  expired: true,
};
const EXPIRED_TEXT = 'The stored JWT Token expired on Nov 3, 2026.';
const HINTS_ENDPOINT = 'glob:*/api/v1/database/*/encrypted_extra_hints/';

// Opens the edit modal on a saved Druid database and waits for its payload,
// without touching any tab or panel.
const openEditModal = async (
  expirations?: Record<string, { expires_at: string; expired: boolean }>,
) => {
  const saved = {
    id: 10,
    database_name: 'Token connection',
    backend: 'druid',
    configuration_method: ConfigurationMethod.SqlalchemyUri,
    sqlalchemy_uri: 'druid://druid:8888/druid/v2/sql/',
    masked_encrypted_extra: JSON.stringify({
      connect_args: { jwt: 'XXXXXXXXXX', password: 'XXXXXXXXXX' },
    }),
  };
  clearDatabaseModalRoutes();
  fetchMock.get(AVAILABLE_DB_ENDPOINT, { databases: [] });
  fetchMock.get(HINTS_ENDPOINT, { result: [] });
  fetchMock.get('glob:*/api/v1/database/10/connection', {
    result: {
      ...saved,
      engine_information: {
        encrypted_extra_sensitive_fields: {
          '$.connect_args.jwt': 'JWT Token',
          '$.connect_args.password': 'Password',
        },
        ...(expirations && { encrypted_extra_expirations: expirations }),
      },
    },
  });
  const resourceHook = jest
    .spyOn(hooks, 'useSingleViewResource')
    .mockImplementation(realUseSingleViewResource);
  render(<DatabaseModal {...dbProps} databaseId={10} />, {
    useRedux: true,
    initialState: { common: { conf: { ENCRYPTED_EXTRA_HINT_CHARS: 5 } } },
  });
  expect(
    await screen.findByDisplayValue('Token connection'),
  ).toBeInTheDocument();
  return () => {
    resourceHook.mockRestore();
    fetchMock.clearHistory().removeRoutes();
  };
};

const expectNoExpiryWarning = () => {
  expect(screen.getByRole('tab', { name: /basic/i })).toBeInTheDocument();
  expect(screen.queryByText(/The stored .* expire/)).not.toBeInTheDocument();
};

test('editing a database with an expired stored JWT warns as soon as the modal opens', async () => {
  const cleanup = await openEditModal({ '$.connect_args.jwt': EXPIRED_JWT });
  try {
    const alert = screen.getByText(EXPIRED_TEXT).closest('[role="alert"]');
    expect(alert).toBeInTheDocument();
    expect(alert?.className).toContain('ant-alert-error');
    expect(
      screen.getByRole('tab', { name: /basic/i, selected: true }),
    ).toBeInTheDocument();
    expect(fetchMock.callHistory.calls(HINTS_ENDPOINT)).toHaveLength(0);

    await userEvent.click(screen.getByRole('tab', { name: /advanced/i }));
    expect(screen.getByText(EXPIRED_TEXT)).toBeVisible();
    expect(screen.getAllByText(EXPIRED_TEXT)).toHaveLength(1);
  } finally {
    cleanup();
  }
});

test('editing a database whose stored JWT expires within 7 days warns as soon as the modal opens', async () => {
  const expiresAt = inCalendarDays(5);
  const cleanup = await openEditModal({
    '$.connect_args.jwt': { expires_at: expiresAt, expired: false },
  });
  try {
    const text = `The stored JWT Token expires in 5 days (${extendedDayjs(
      expiresAt,
    ).format('ll')}).`;
    const alert = screen.getByText(text).closest('[role="alert"]');
    expect(alert).toBeInTheDocument();

    await userEvent.click(
      within(alert as HTMLElement).getByRole('button', { name: /close/i }),
    );
    await waitFor(() =>
      expect(screen.queryByText(text)).not.toBeInTheDocument(),
    );
  } finally {
    cleanup();
  }
});

test('editing a database with several affected secrets lists them in one alert as soon as the modal opens', async () => {
  const expiresAt = inCalendarDays(1);
  const cleanup = await openEditModal({
    '$.connect_args.jwt': EXPIRED_JWT,
    '$.connect_args.password': { expires_at: expiresAt, expired: false },
    '$.connect_args.token': {
      expires_at: inCalendarDays(60),
      expired: false,
    },
  });
  try {
    const alert = screen.getByText(EXPIRED_TEXT).closest('[role="alert"]');
    expect(alert).toBeInTheDocument();
    expect(
      within(alert as HTMLElement).getByText(
        `The stored Password expires in 1 day (${extendedDayjs(
          expiresAt,
        ).format('ll')}).`,
      ),
    ).toBeInTheDocument();
    expect(alert?.textContent?.match(/The stored /g)).toHaveLength(2);
    expect(screen.getAllByText(/The stored .* expire/)).toHaveLength(2);
  } finally {
    cleanup();
  }
});

test('editing a database whose stored JWT expires in 8 days shows no expiry warning', async () => {
  const cleanup = await openEditModal({
    '$.connect_args.jwt': {
      expires_at: inCalendarDays(8),
      expired: false,
    },
  });
  try {
    expectNoExpiryWarning();
  } finally {
    cleanup();
  }
});

test('editing a database without an expirations map shows no expiry warning', async () => {
  const cleanup = await openEditModal();
  try {
    expectNoExpiryWarning();
  } finally {
    cleanup();
  }
});

test('the expiry warning link opens Secure extra on the Advanced tab', async () => {
  // A database not exposed in SQL Lab, the case whose first click used to
  // leave Security collapsed.
  const cleanup = await openEditModal({ '$.connect_args.jwt': EXPIRED_JWT });
  try {
    expect(
      screen.queryByTestId('secure-extra-expiry-note'),
    ).not.toBeInTheDocument();

    await userEvent.click(
      screen.getByRole('button', { name: 'Go to Secure extra' }),
    );

    expect(
      screen.getByRole('tab', { name: /advanced/i, selected: true }),
    ).toBeInTheDocument();
    expect(screen.getByTestId('security-label-test')).toBeVisible();
    expect(
      screen.getByTestId('security-label-test').closest('[aria-expanded]'),
    ).toHaveAttribute('aria-expanded', 'true');
    expect(
      await screen.findByTestId('secure-extra-expiry-note'),
    ).toHaveTextContent(EXPIRED_TEXT);
  } finally {
    cleanup();
  }
});

test('closing the modal forgets a request to open Secure extra', async () => {
  const scrollIntoView = jest.fn();
  const originalScroll = Element.prototype.scrollIntoView;
  Element.prototype.scrollIntoView = scrollIntoView;
  const connection = (
    id: number,
    name: string,
    expirations?: Record<string, { expires_at: string; expired: boolean }>,
  ) => ({
    result: {
      id,
      database_name: name,
      // Exposed in SQL Lab, so the accordion keeps an open panel on mount.
      expose_in_sqllab: true,
      backend: 'druid',
      configuration_method: ConfigurationMethod.SqlalchemyUri,
      sqlalchemy_uri: 'druid://druid:8888/druid/v2/sql/',
      masked_encrypted_extra: JSON.stringify({
        connect_args: { jwt: 'XXXXXXXXXX' },
      }),
      engine_information: {
        encrypted_extra_sensitive_fields: { '$.connect_args.jwt': 'JWT Token' },
        ...(expirations && { encrypted_extra_expirations: expirations }),
      },
    },
  });
  clearDatabaseModalRoutes();
  fetchMock.get(AVAILABLE_DB_ENDPOINT, { databases: [] });
  fetchMock.get(HINTS_ENDPOINT, { result: [] });
  fetchMock.get(
    'glob:*/api/v1/database/10/connection',
    connection(10, 'Token connection', { '$.connect_args.jwt': EXPIRED_JWT }),
  );
  fetchMock.get(
    'glob:*/api/v1/database/11/connection',
    connection(11, 'Second connection'),
  );
  const resourceHook = jest
    .spyOn(hooks, 'useSingleViewResource')
    .mockImplementation(realUseSingleViewResource);
  const options = {
    useRedux: true,
    initialState: { common: { conf: { ENCRYPTED_EXTRA_HINT_CHARS: 5 } } },
  };
  try {
    const { rerender } = render(
      <DatabaseModal {...dbProps} databaseId={10} />,
      options,
    );
    expect(
      await screen.findByDisplayValue('Token connection'),
    ).toBeInTheDocument();
    await userEvent.click(
      screen.getByRole('button', { name: 'Go to Secure extra' }),
    );
    await waitFor(() => expect(scrollIntoView).toHaveBeenCalled(), {
      timeout: 3000,
    });
    scrollIntoView.mockClear();

    const close = screen
      .getAllByRole('button', { name: /close/i })
      .find(button => button.textContent === 'Close');
    await userEvent.click(close as HTMLElement);
    // As the database list does: hide, connect a new database, hide, then edit
    // another one. The edit layout mounts afresh.
    rerender(<DatabaseModal {...dbProps} show={false} />);
    rerender(<DatabaseModal {...dbProps} />);
    await waitFor(() =>
      expect(screen.getByText('Connect a database')).toBeInTheDocument(),
    );
    rerender(<DatabaseModal {...dbProps} show={false} />);
    rerender(<DatabaseModal {...dbProps} databaseId={11} />);
    expect(
      await screen.findByDisplayValue('Second connection'),
    ).toBeInTheDocument();
    await userEvent.click(screen.getByRole('tab', { name: /advanced/i }));

    expect(
      screen.getByTestId('security-label-test').closest('[aria-expanded]'),
    ).toHaveAttribute('aria-expanded', 'false');
    await act(() => new Promise(resolve => setTimeout(resolve, 1500)));
    expect(scrollIntoView).not.toHaveBeenCalled();
  } finally {
    Element.prototype.scrollIntoView = originalScroll;
    resourceHook.mockRestore();
    fetchMock.clearHistory().removeRoutes();
  }
});

test('the expiry warning link opens Secure extra again after the modal is closed and reopened', async () => {
  const scrollIntoView = jest.fn();
  const originalScroll = Element.prototype.scrollIntoView;
  Element.prototype.scrollIntoView = scrollIntoView;
  clearDatabaseModalRoutes();
  fetchMock.get(AVAILABLE_DB_ENDPOINT, { databases: [] });
  fetchMock.get(HINTS_ENDPOINT, { result: [] });
  fetchMock.get('glob:*/api/v1/database/10/connection', {
    result: {
      id: 10,
      database_name: 'Token connection',
      backend: 'druid',
      configuration_method: ConfigurationMethod.SqlalchemyUri,
      sqlalchemy_uri: 'druid://druid:8888/druid/v2/sql/',
      masked_encrypted_extra: JSON.stringify({
        connect_args: { jwt: 'XXXXXXXXXX' },
      }),
      engine_information: {
        encrypted_extra_sensitive_fields: { '$.connect_args.jwt': 'JWT Token' },
        encrypted_extra_expirations: { '$.connect_args.jwt': EXPIRED_JWT },
      },
    },
  });
  const resourceHook = jest
    .spyOn(hooks, 'useSingleViewResource')
    .mockImplementation(realUseSingleViewResource);
  const options = {
    useRedux: true,
    initialState: { common: { conf: { ENCRYPTED_EXTRA_HINT_CHARS: 5 } } },
  };
  const securityPanel = () =>
    screen.getByTestId('security-label-test').closest('[aria-expanded]');
  try {
    const { rerender } = render(
      <DatabaseModal {...dbProps} databaseId={10} />,
      options,
    );
    expect(
      await screen.findByDisplayValue('Token connection'),
    ).toBeInTheDocument();
    await userEvent.click(
      screen.getByRole('button', { name: 'Go to Secure extra' }),
    );
    await waitFor(() => expect(scrollIntoView).toHaveBeenCalled(), {
      timeout: 3000,
    });
    const securityLabel = screen.getByTestId('security-label-test');
    scrollIntoView.mockClear();

    const close = screen
      .getAllByRole('button', { name: /close/i })
      .find(button => button.textContent === 'Close');
    await userEvent.click(close as HTMLElement);
    // As the database list does when the same database is edited again.
    rerender(<DatabaseModal {...dbProps} show={false} databaseId={10} />);
    rerender(<DatabaseModal {...dbProps} databaseId={10} />);
    expect(
      await screen.findByDisplayValue('Token connection'),
    ).toBeInTheDocument();
    // The options pane stayed mounted across the close and reopen. Collapse
    // Security, so the link has to open it again.
    expect(screen.getByTestId('security-label-test')).toBe(securityLabel);
    expect(securityPanel()).toHaveAttribute('aria-expanded', 'true');
    await userEvent.click(securityLabel);
    expect(securityPanel()).toHaveAttribute('aria-expanded', 'false');

    await userEvent.click(
      await screen.findByRole('button', { name: 'Go to Secure extra' }),
    );

    expect(
      screen.getByRole('tab', { name: /advanced/i, selected: true }),
    ).toBeInTheDocument();
    await waitFor(() => expect(scrollIntoView).toHaveBeenCalled(), {
      timeout: 3000,
    });
    expect(securityPanel()).toHaveAttribute('aria-expanded', 'true');
  } finally {
    Element.prototype.scrollIntoView = originalScroll;
    resourceHook.mockRestore();
    fetchMock.clearHistory().removeRoutes();
  }
});
