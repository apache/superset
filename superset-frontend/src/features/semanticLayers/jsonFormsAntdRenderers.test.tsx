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
import { useMemo, useState } from 'react';
import {
  fireEvent,
  render,
  screen,
  selectOption,
  userEvent,
  waitFor,
} from 'spec/helpers/testing-library';
import { JsonForms } from '@jsonforms/react';
import type { JsonSchema } from '@jsonforms/core';
import { cellRegistryEntries } from '@great-expectations/jsonforms-antd-renderers';
import { renderers, buildUiSchema, sanitizeSchema } from './jsonFormsHelpers';

/**
 * Real-render smoke test for @great-expectations/jsonforms-antd-renderers.
 *
 * The package has NO antd 6 release — it is pinned onto antd 6 via a
 * package.json override — and it renders forms from runtime schemas, so a
 * breaking antd change in its renderers is invisible to TypeScript. The
 * connect flow tests mock <JsonForms /> away, leaving this the only
 * coverage that the vendor's renderers actually mount against antd 6.
 * Renders exactly the way the connect flow does (same renderers, cells, and
 * uischema builder).
 */

const schema = sanitizeSchema({
  type: 'object',
  properties: {
    account: {
      type: 'string',
      title: 'Account',
    },
    warehouse: {
      type: 'string',
      title: 'Warehouse',
      enum: ['wh_small', 'wh_large'],
    },
    use_ssl: {
      type: 'boolean',
      title: 'Use SSL',
    },
    port: {
      type: 'number',
      title: 'Port',
    },
  },
  required: ['account'],
} as JsonSchema);

const setup = (data: Record<string, unknown> = {}) => {
  const onChange = jest.fn();
  render(
    <JsonForms
      schema={schema}
      uischema={buildUiSchema(schema)}
      data={data}
      renderers={renderers}
      cells={cellRegistryEntries}
      validationMode="ValidateAndHide"
      onChange={onChange}
    />,
  );
  return onChange;
};

test('renders string, enum, boolean, and number controls from a schema', () => {
  setup();

  // string + number → real inputs with their schema titles as labels
  expect(screen.getByLabelText('Account')).toBeInTheDocument();
  expect(screen.getByLabelText('Port')).toBeInTheDocument();
  // enum → an antd select (combobox role)
  expect(screen.getByRole('combobox', { name: 'Warehouse' })).toBeVisible();
  // boolean control renders with its title
  expect(screen.getByText('Use SSL')).toBeInTheDocument();
});

test('typing into a text control propagates through onChange', async () => {
  const onChange = setup();

  const input = screen.getByLabelText('Account');
  await userEvent.type(input, 'acme');
  // commit the value; avoid userEvent.tab() — the vendor's checkbox id
  // ("#/properties/use_ssl-input") breaks nwsapi's focusable-element scan
  fireEvent.blur(input);
  await waitFor(() =>
    expect(onChange).toHaveBeenCalledWith(
      expect.objectContaining({
        data: expect.objectContaining({ account: 'acme' }),
      }),
    ),
  );
});

test('enum control opens an antd 6 dropdown and selects an option', async () => {
  const onChange = setup();

  await selectOption('wh_large', 'Warehouse');

  await waitFor(() =>
    expect(onChange).toHaveBeenCalledWith(
      expect.objectContaining({
        data: expect.objectContaining({ warehouse: 'wh_large' }),
      }),
    ),
  );
});

const pemPlaceholder =
  '-----BEGIN PRIVATE KEY-----\nMIIEv…\n-----END PRIVATE KEY-----';

test('ordinary string controls retain the vendor default display', () => {
  const schema: JsonSchema = {
    type: 'object',
    properties: {
      schema: { type: 'string', title: 'Schema', default: 'PUBLIC' },
    },
  };
  render(
    <JsonForms
      schema={schema}
      uischema={buildUiSchema(schema)}
      data={{}}
      renderers={renderers}
      cells={cellRegistryEntries}
    />,
  );
  expect(screen.getByRole('textbox', { name: 'Schema' })).toHaveValue('PUBLIC');
});

test.each([
  [false, false],
  [true, false],
  [false, true],
  [true, true],
])(
  'manual fields remain typeable during discovery (refreshing=%s, stale=%s)',
  (refreshingSchema, staleSchemaOptions) => {
    const schema = {
      type: 'object',
      properties: {
        database: {
          type: 'string',
          title: 'Database',
          'x-dynamic': true,
          'x-dependsOn': ['account'],
        },
      },
    } as JsonSchema;
    render(
      <JsonForms
        schema={schema}
        uischema={buildUiSchema(schema)}
        data={{}}
        renderers={renderers}
        cells={cellRegistryEntries}
        config={{
          refreshingSchema,
          staleSchemaOptions,
          formData: { account: 'synthetic' },
        }}
      />,
    );
    expect(screen.getByRole('textbox', { name: 'Database' })).toBeEnabled();
  },
);
test('dynamic text keeps focus and both characters when discovery starts and finishes', async () => {
  const schema = {
    type: 'object',
    properties: {
      account: { type: 'string', title: 'Account' },
      database: {
        type: 'string',
        title: 'Database',
        'x-dynamic': true,
        'x-dependsOn': ['account'],
      },
      schema: {
        type: 'string',
        title: 'Schema',
        'x-dynamic': true,
        'x-dependsOn': ['database'],
      },
    },
  } as JsonSchema;
  function DiscoveryForm({ finished = false }: { finished?: boolean }) {
    const [data, setData] = useState<Record<string, unknown>>({
      account: 'synthetic',
    });
    return (
      <JsonForms
        schema={schema}
        uischema={buildUiSchema(schema)}
        data={data}
        renderers={renderers}
        cells={cellRegistryEntries}
        config={{
          // The host starts discovery when the dependent field can refresh.
          refreshingSchema: !!data.database && !finished,
          formData: data,
        }}
        onChange={({ data }: { data: Record<string, unknown> }) =>
          setData(data)
        }
      />
    );
  }
  const { rerender } = render(<DiscoveryForm />);
  const input = screen.getByRole('textbox', { name: 'Database' });
  // Allow JSON Forms' debounced onChange to notify the host between keys.
  await userEvent.type(input, 'ab', { delay: 50 });
  const currentInput = screen.getByRole<HTMLInputElement>('textbox', {
    name: 'Database',
  });
  expect({
    value: currentInput.value,
    sameInput: currentInput === input,
    focusOnBody: document.activeElement === document.body,
  }).toEqual({ value: 'ab', sameInput: true, focusOnBody: false });
  expect(input).toHaveFocus();
  expect(screen.getByRole('textbox', { name: 'Database' })).toBe(input);
  rerender(<DiscoveryForm finished />);
  expect(screen.getByRole('textbox', { name: 'Database' })).toBe(input);
  expect(input).toHaveValue('ab');
  expect(input).toHaveFocus();
});

const keyHelp = 'Paste the whole key, including the BEGIN and END lines.';
const passwordHelp = 'Leave blank for an unencrypted key.';
// Pydantic's SecretStr | None inside a discriminated auth union.
const credentialSchema = {
  type: 'object',
  $defs: {
    PrivateKey: {
      type: 'object',
      title: 'Private key',
      properties: {
        identity: {
          type: 'string',
          title: 'Username',
          description: 'User for this connection.',
        },
        key_material: {
          type: 'string',
          title: 'Private key',
          format: 'password',
          writeOnly: true,
          'x-input-type': 'pem',
          description: keyHelp,
          examples: [pemPlaceholder],
        },
        passphrase: {
          title: 'Private key password',
          description: passwordHelp,
          default: null,
          anyOf: [
            { type: 'string', format: 'password', writeOnly: true },
            { type: 'null' },
          ],
        },
      },
      required: ['identity', 'key_material'],
    },
    Password: {
      type: 'object',
      title: 'Password',
      properties: {
        password: { type: 'string', format: 'password', title: 'Password' },
      },
      required: ['password'],
    },
  },
  properties: {
    credentials: {
      title: 'Authentication',
      oneOf: [{ $ref: '#/$defs/PrivateKey' }, { $ref: '#/$defs/Password' }],
    },
  },
} as JsonSchema;

function setupCredentials(privateKey = '', password?: string | null) {
  const onChange = jest.fn();
  render(
    <JsonForms
      schema={credentialSchema}
      uischema={buildUiSchema(credentialSchema)}
      data={{
        credentials: {
          identity: 'synthetic_user',
          key_material: privateKey,
          ...(password === undefined ? {} : { passphrase: password }),
        },
      }}
      renderers={renderers}
      cells={cellRegistryEntries}
      onChange={onChange}
    />,
  );
  return onChange;
}

test.each([null, undefined, '', 'XXXXXXXXXX'])(
  'nullable password is one optional input for %s',
  async password => {
    const onChange = setupCredentials('XXXXXXXXXX', password);
    const input = screen.getByLabelText('Private key password');
    expect(input).toHaveAttribute('type', 'password');
    expect(input).toHaveAttribute('autoComplete', 'new-password');
    expect(input).toHaveValue(password ?? '');
    expect(screen.queryByText('anyOf-0')).not.toBeInTheDocument();
    expect(screen.queryByText('anyOf-1')).not.toBeInTheDocument();
    // Optional help moves into the label tooltip.
    expect(screen.queryByText(passwordHelp)).not.toBeInTheDocument();
    // The real auth union remains selectable.
    expect(screen.getByRole('radio', { name: 'Password' })).toBeInTheDocument();
    await waitFor(() => expect(onChange).toHaveBeenCalled());
    expect(onChange.mock.calls.at(-1)[0].data.credentials.passphrase).toBe(
      password,
    );
    fireEvent.change(input, { target: { value: 'synthetic-passphrase' } });
    await waitFor(() =>
      expect(onChange.mock.calls.at(-1)[0].data.credentials.passphrase).toBe(
        'synthetic-passphrase',
      ),
    );
    fireEvent.change(input, { target: { value: '' } });
    await waitFor(() =>
      expect(onChange.mock.calls.at(-1)[0].data.credentials.passphrase).toBe(
        '',
      ),
    );
  },
);

test('PEM control preserves newlines and shows its shape and help', async () => {
  const onChange = setupCredentials();
  const input = screen.getByRole('textbox', { name: 'Private key' });
  expect(input.tagName).toBe('TEXTAREA');
  expect(input).toHaveAttribute('placeholder', pemPlaceholder);
  expect(input).toHaveAttribute('autoComplete', 'new-password');
  expect(screen.getByText(keyHelp)).toBeVisible();
  expect(
    screen.queryByText('User for this connection.'),
  ).not.toBeInTheDocument();
  const value =
    '-----BEGIN PRIVATE KEY-----\nSYNTHETIC\n-----END PRIVATE KEY-----';
  fireEvent.change(input, { target: { value } });
  await waitFor(() =>
    expect(onChange.mock.calls.at(-1)[0].data.credentials.key_material).toBe(
      value,
    ),
  );
  expect(input).toHaveValue(value);
});

test.each([
  'SYNTHETIC',
  '-----BEGIN PRIVATE KEY-----\nSYNTHETIC',
  '-----BEGIN PRIVATE KEY-----\nSYNTHETIC\n-----END RSA PRIVATE KEY-----',
])('PEM control explains missing or mismatched boundaries: %s', privateKey => {
  setupCredentials(privateKey);
  expect(
    screen.getByText('Include matching BEGIN and END private key lines.'),
  ).toBeVisible();
  expect(screen.getByRole('textbox', { name: 'Private key' })).toBeEnabled();
});

test('saved masked key does not gain a PEM error or change its value', async () => {
  const onChange = setupCredentials('XXXXXXXXXX');
  expect(
    screen.queryByText('Include matching BEGIN and END private key lines.'),
  ).not.toBeInTheDocument();
  await waitFor(() => expect(onChange).toHaveBeenCalled());
  expect(onChange.mock.calls.at(-1)[0].data.credentials.key_material).toBe(
    'XXXXXXXXXX',
  );
  expect(onChange.mock.calls.at(-1)[0].errors).toEqual([]);
});

const anyDatabaseSchema = (values: string[] = ['ZZZ', 'AAA']) =>
  sanitizeSchema({
    type: 'object',
    properties: {
      database: {
        type: 'string',
        title: 'Database',
        enum: values,
        'x-dynamic': true,
        'x-anyOption': {
          label: 'Any database',
          description: 'choose when adding views',
        },
        'x-allowCustomValue': true,
        'x-pairedFlag': 'allow_changing_database',
        'x-dependsOn': ['account'],
      },
      allow_changing_database: { type: 'boolean', default: false },
    },
  } as JsonSchema);

function AnyDatabaseForm({
  initial = { database: 'ZZZ', allow_changing_database: true },
  values,
  onChange = jest.fn(),
  refreshingSchema = false,
}: {
  initial?: Record<string, unknown>;
  refreshingSchema?: boolean;
  values?: string[];
  onChange?: jest.Mock;
}) {
  const [data, setData] = useState(initial);
  const schema = useMemo(() => anyDatabaseSchema(values), [values]);
  return (
    <JsonForms
      schema={schema}
      uischema={buildUiSchema(schema)}
      data={data}
      renderers={renderers}
      cells={cellRegistryEntries}
      config={{ refreshingSchema, formData: data }}
      onChange={event => {
        setData(event.data);
        onChange(event);
      }}
    />
  );
}

test('Any stays first before AAA and a selected value; selecting it writes the pair', async () => {
  const onChange = jest.fn();
  render(<AnyDatabaseForm onChange={onChange} />);
  expect(screen.queryByRole('checkbox')).not.toBeInTheDocument();
  expect(screen.getByText('choose when adding views')).toBeInTheDocument();
  await userEvent.click(screen.getByRole('combobox', { name: 'Database' }));
  const options = await screen.findAllByRole('option');
  expect(options[0]).toHaveTextContent('Any database');
  await userEvent.click(
    screen.getByText('Any database', {
      selector: '.ant-select-item-option-content',
    }),
  );
  await waitFor(() =>
    expect(onChange).toHaveBeenLastCalledWith(
      expect.objectContaining({
        data: { database: '', allow_changing_database: true },
        errors: [],
      }),
    ),
  );
});

test.each([{ values: [] }, { values: ['AAA'] }])(
  'manual names pass AJV with discovery $values',
  async ({ values }) => {
    const onChange = jest.fn();
    render(<AnyDatabaseForm values={values} onChange={onChange} />);
    const input = screen.getByRole('combobox', { name: 'Database' });
    await userEvent.clear(input);
    await userEvent.type(input, 'Any');
    await waitFor(() =>
      expect(onChange).toHaveBeenLastCalledWith(
        expect.objectContaining({
          data: { database: 'Any', allow_changing_database: false },
          errors: [],
        }),
      ),
    );
    expect(
      onChange.mock.calls.every(
        ([event]) =>
          event.data.database === 'ZZZ' ||
          event.data.allow_changing_database === (event.data.database === ''),
      ),
    ).toBe(true);
  },
);

test('untouched legacy pair survives schema refresh; explicit same-name selection fixes it', async () => {
  const onChange = jest.fn();
  const { rerender } = render(<AnyDatabaseForm onChange={onChange} />);
  rerender(
    <AnyDatabaseForm values={['ZZZ', 'AAA', 'BBB']} onChange={onChange} />,
  );
  await waitFor(() =>
    expect(onChange).toHaveBeenLastCalledWith(
      expect.objectContaining({
        data: { database: 'ZZZ', allow_changing_database: true },
      }),
    ),
  );
  await userEvent.click(screen.getByRole('combobox', { name: 'Database' }));
  await userEvent.click(
    await screen.findByText('ZZZ', {
      selector: '.ant-select-item-option-content',
    }),
  );
  await waitFor(() =>
    expect(onChange).toHaveBeenLastCalledWith(
      expect.objectContaining({
        data: { database: 'ZZZ', allow_changing_database: false },
      }),
    ),
  );
});

test('Any control shows discovery loading without blocking manual input', async () => {
  render(
    <AnyDatabaseForm
      initial={{ database: '', allow_changing_database: true, account: 'test' }}
      refreshingSchema
    />,
  );
  expect(screen.getByPlaceholderText('Loading...')).toBeEnabled();
  await userEvent.type(
    screen.getByRole('combobox', { name: 'Database' }),
    'manual',
  );
  expect(screen.getByRole('combobox', { name: 'Database' })).toHaveValue(
    'manual',
  );
});

test('Any remains first while typing filters suggestions case-insensitively', async () => {
  render(<AnyDatabaseForm values={['ANALYTICS', 'REPORTING']} />);
  const input = screen.getByRole('combobox', { name: 'Database' });
  await userEvent.clear(input);
  await userEvent.type(input, 'aNa');
  const options = await screen.findAllByRole('option');
  expect(options.map(option => option.textContent)).toEqual([
    'Any database',
    'ANALYTICS',
  ]);
});

test('nested opted-in fields never write a dotted property at the data root', async () => {
  const child = anyDatabaseSchema([]).properties!.database;
  const schema = {
    type: 'object',
    properties: { nested: { type: 'object', properties: { database: child } } },
  } as JsonSchema;
  const onChange = jest.fn();
  render(
    <JsonForms
      schema={schema}
      uischema={{
        type: 'Control',
        scope: '#/properties/nested/properties/database',
      }}
      data={{ nested: { database: 'OLD' } }}
      renderers={renderers}
      cells={cellRegistryEntries}
      onChange={onChange}
    />,
  );
  const input = screen.getByRole('textbox', { name: /Database/ });
  fireEvent.change(input, { target: { value: 'NEW' } });
  await waitFor(() =>
    expect(onChange).toHaveBeenLastCalledWith(
      expect.objectContaining({ data: { nested: { database: 'NEW' } } }),
    ),
  );
});

const renderForm = (
  formSchema: JsonSchema,
  data: Record<string, unknown> = {},
) => {
  const onChange = jest.fn();
  const view = render(
    <JsonForms
      schema={formSchema}
      uischema={buildUiSchema(formSchema)}
      data={data}
      renderers={renderers}
      cells={cellRegistryEntries}
      // The modal passes its form data so dynamic fields can check inputs.
      config={{ formData: data }}
      onChange={onChange}
    />,
  );
  return { onChange, ...view };
};

test('a placeholder comes only from examples, never from the label', () => {
  renderForm({
    type: 'object',
    properties: {
      account: { type: 'string', title: 'Account', examples: ['abc123'] },
      role: { type: 'string', title: 'Role' },
    },
  } as JsonSchema);
  expect(screen.getByRole('textbox', { name: 'Account' })).toHaveAttribute(
    'placeholder',
    'e.g. abc123',
  );
  expect(screen.getByRole('textbox', { name: 'Role' })).toHaveAttribute(
    'placeholder',
    '',
  );
});

test('bounded numbers use an input with a unit instead of a slider', async () => {
  const { onChange } = renderForm(
    {
      type: 'object',
      properties: {
        timeout_seconds: {
          type: 'integer',
          title: 'Request timeout',
          minimum: 1,
          maximum: 60,
          'x-unit': 'seconds',
        },
      },
    } as JsonSchema,
    { timeout_seconds: 30 },
  );
  expect(screen.queryByRole('slider')).not.toBeInTheDocument();
  const input = screen.getByRole('spinbutton', { name: 'Request timeout' });
  expect(input).toHaveValue('30');
  expect(screen.getByText('seconds')).toBeInTheDocument();
  fireEvent.change(input, { target: { value: '45' } });
  await waitFor(() =>
    expect(onChange.mock.calls.at(-1)[0].data.timeout_seconds).toBe(45),
  );
});

test('an untouched number displays its default without adding configuration', async () => {
  const { onChange } = renderForm({
    type: 'object',
    properties: {
      timeout: { type: 'integer', title: 'Timeout', default: 30 },
    },
  } as JsonSchema);
  expect(screen.getByRole('spinbutton', { name: 'Timeout' })).toHaveValue('30');
  await waitFor(() => expect(onChange.mock.calls.at(-1)[0].data).toEqual({}));
});

test.each([
  { type: 'integer' },
  { type: ['integer', 'null'] },
] satisfies JsonSchema[])(
  'integer input rounds fractions for %j',
  async integerSchema => {
    const { onChange } = renderForm({
      type: 'object',
      properties: { limit: { ...integerSchema, title: 'Limit' } },
    });
    const input = screen.getByRole('spinbutton', { name: 'Limit' });
    await userEvent.type(input, '2.5');
    await userEvent.tab();
    expect(input).toHaveValue('3');
    await waitFor(() => {
      expect(onChange.mock.calls.at(-1)[0].data).toEqual({ limit: 3 });
      expect(onChange.mock.calls.at(-1)[0].errors).toEqual([]);
    });
  },
);

test.each([undefined, 45])(
  'replacing a number with initial value %s does not reinsert its default',
  async initialValue => {
    const numberSchema: JsonSchema = {
      type: 'object',
      properties: {
        timeout: { type: 'integer', title: 'Timeout', default: 30 },
      },
    };
    const onChange = jest.fn();
    function NumberForm() {
      const [data, setData] = useState<Record<string, unknown>>(
        initialValue === undefined ? {} : { timeout: initialValue },
      );
      return (
        <JsonForms
          schema={numberSchema}
          uischema={buildUiSchema(numberSchema)}
          data={data}
          renderers={renderers}
          cells={cellRegistryEntries}
          onChange={change => {
            setData(change.data);
            onChange(change);
          }}
        />
      );
    }
    render(<NumberForm />);
    const input = screen.getByRole('spinbutton', { name: 'Timeout' });
    expect(input).toHaveValue(String(initialValue ?? 30));
    await userEvent.type(input, '{End}{Backspace}{Backspace}5', { delay: 50 });
    expect(input).toHaveValue('5');
    await waitFor(() =>
      expect(onChange.mock.calls.at(-1)[0].data).toEqual({ timeout: 5 }),
    );
  },
);

test('clearing a nullable number stores null', async () => {
  const { onChange } = renderForm(
    {
      type: 'object',
      properties: {
        limit: { type: ['integer', 'null'], title: 'Limit' },
      },
    } as JsonSchema,
    { limit: 5 },
  );
  fireEvent.change(screen.getByRole('spinbutton', { name: 'Limit' }), {
    target: { value: '' },
  });
  await waitFor(() =>
    expect(onChange.mock.calls.at(-1)[0].data).toEqual({ limit: null }),
  );
});

test('x-help-visible also shows help under a named-option select', () => {
  renderForm({
    type: 'object',
    properties: {
      region: {
        type: 'string',
        title: 'Region',
        enum: ['a', 'b'],
        'x-enumNames': ['Region A', 'Region B'],
        description: 'Pick the region of your account.',
        'x-help-visible': true,
      },
    },
  } as JsonSchema);
  expect(screen.getByText('Pick the region of your account.')).toBeVisible();
});

test('fields sharing an x-row render side by side', () => {
  renderForm({
    type: 'object',
    properties: {
      warehouse: { type: 'string', title: 'Warehouse', 'x-row': 'compute' },
      role: { type: 'string', title: 'Role', 'x-row': 'compute' },
    },
  } as JsonSchema);
  const rowOf = (name: string) =>
    screen.getByRole('textbox', { name }).closest('.ant-col-sm-12')
      ?.parentElement;
  expect(rowOf('Warehouse')).toBeTruthy();
  expect(rowOf('Warehouse')).toBe(rowOf('Role'));
});

test('x-hidden fields are not rendered but keep their stored value', async () => {
  const { onChange } = renderForm(
    {
      type: 'object',
      properties: {
        token: { type: 'string', title: 'Token' },
        max_pages: { type: 'integer', title: 'Max pages', 'x-hidden': true },
      },
    } as JsonSchema,
    { token: 'synthetic', max_pages: 7 },
  );
  expect(
    screen.queryByRole('spinbutton', { name: 'Max pages' }),
  ).not.toBeInTheDocument();
  fireEvent.change(screen.getByRole('textbox', { name: 'Token' }), {
    target: { value: 'changed' },
  });
  await waitFor(() =>
    expect(onChange.mock.calls.at(-1)[0].data).toEqual({
      token: 'changed',
      max_pages: 7,
    }),
  );
});

const advancedSchema = {
  type: 'object',
  properties: {
    token: { type: 'string', title: 'Token' },
    host: {
      type: 'string',
      title: 'Host',
      minLength: 3,
      'x-advanced': true,
    },
  },
  required: ['token'],
} as JsonSchema;

test('advanced fields start collapsed and open on click', async () => {
  renderForm(advancedSchema);
  expect(screen.getByText('Advanced settings')).toBeVisible();
  expect(screen.getByRole('textbox', { name: 'Token' })).toBeVisible();
  expect(screen.queryByRole('textbox', { name: 'Host' })).toBeNull();
  await userEvent.click(screen.getByText('Advanced settings'));
  await waitFor(() =>
    expect(screen.getByRole('textbox', { name: 'Host' })).toBeVisible(),
  );
});

test('advanced settings open when one of their fields has an error', async () => {
  render(
    <JsonForms
      schema={advancedSchema}
      uischema={buildUiSchema(advancedSchema)}
      data={{ token: 'synthetic', host: 'x' }}
      renderers={renderers}
      cells={cellRegistryEntries}
      validationMode="ValidateAndShow"
    />,
  );
  await waitFor(() =>
    expect(screen.getByRole('textbox', { name: 'Host' })).toBeVisible(),
  );
});

test('advanced settings open on an error even while errors are hidden', async () => {
  // The modal disables saving while errors exist, so it never reaches
  // ValidateAndShow with an error to show.
  render(
    <JsonForms
      schema={advancedSchema}
      uischema={buildUiSchema(advancedSchema)}
      data={{ token: 'synthetic', host: 'x' }}
      renderers={renderers}
      cells={cellRegistryEntries}
      validationMode="ValidateAndHide"
    />,
  );
  await waitFor(() =>
    expect(screen.getByRole('textbox', { name: 'Host' })).toBeVisible(),
  );
});

test('advanced settings open for an error inside a nested advanced object', async () => {
  const nestedSchema = {
    type: 'object',
    properties: {
      token: { type: 'string', title: 'Token' },
      proxy: {
        type: 'object',
        title: 'Proxy',
        'x-advanced': true,
        properties: { url: { type: 'string', title: 'URL' } },
        required: ['url'],
      },
    },
  } as JsonSchema;
  render(
    <JsonForms
      schema={nestedSchema}
      uischema={buildUiSchema(nestedSchema)}
      data={{ token: 'synthetic', proxy: {} }}
      renderers={renderers}
      cells={cellRegistryEntries}
    />,
  );
  await waitFor(() =>
    expect(screen.getByRole('textbox', { name: 'URL' })).toBeVisible(),
  );
});

test('a description that repeats the label shows no tooltip icon', () => {
  renderForm({
    type: 'object',
    properties: {
      username: {
        type: 'string',
        title: 'Username',
        description: 'The username.',
        'x-tooltip': false,
      },
      warehouse: {
        type: 'string',
        title: 'Warehouse',
        description: 'Compute used to run queries.',
      },
    },
  } as JsonSchema);
  expect(screen.getAllByRole('img', { name: 'info-circle' })).toHaveLength(1);
  expect(
    screen.queryByText('Compute used to run queries.'),
  ).not.toBeInTheDocument();
});

test.each([
  { type: 'string' },
  { type: 'string', enum: ['small', 'large'] },
] satisfies JsonSchema[])(
  'keyboard focus reaches help for %j',
  async fieldSchema => {
    renderForm({
      type: 'object',
      properties: {
        warehouse: {
          ...fieldSchema,
          title: 'Warehouse',
          description: 'Compute used to run queries.',
        },
      },
    });
    expect(screen.queryByRole('tooltip')).not.toBeInTheDocument();
    await userEvent.tab();
    expect(screen.getByRole('img', { name: 'info-circle' })).toHaveFocus();
    expect(await screen.findByRole('tooltip')).toHaveTextContent(
      'Compute used to run queries.',
    );
  },
);

test('x-help-visible keeps the description under the field', () => {
  renderForm({
    type: 'object',
    properties: {
      region: {
        type: 'string',
        title: 'Region',
        description: 'Must match the region of your account.',
        'x-help-visible': true,
      },
    },
  } as JsonSchema);
  expect(
    screen.getByText('Must match the region of your account.'),
  ).toBeVisible();
  expect(
    screen.queryByRole('img', { name: 'info-circle' }),
  ).not.toBeInTheDocument();
});

test('a discovered list waits as a disabled select until its inputs are filled', () => {
  const pending = {
    service_token: 'Enter a service token first',
    account_id: 'Select an account first',
  };
  renderForm({
    type: 'object',
    properties: {
      service_token: { type: 'string', title: 'Service token' },
      account_id: {
        type: 'string',
        title: 'Account',
        'x-dynamic': true,
        'x-dependsOn': ['service_token'],
        'x-pending': pending,
      },
      project_id: {
        type: 'string',
        title: 'Project',
        'x-dynamic': true,
        'x-dependsOn': ['service_token', 'account_id'],
        'x-pending': pending,
      },
    },
  } as JsonSchema);
  expect(screen.getByRole('combobox', { name: 'Account' })).toBeDisabled();
  expect(screen.getAllByText('Enter a service token first')).toHaveLength(2);
  expect(
    screen.queryByRole('textbox', { name: 'Account' }),
  ).not.toBeInTheDocument();
});

test('a pending list keeps showing a stored value', () => {
  renderForm(
    {
      type: 'object',
      properties: {
        service_token: { type: 'string', title: 'Service token' },
        account_id: {
          type: 'string',
          title: 'Account',
          'x-dynamic': true,
          'x-dependsOn': ['service_token'],
          'x-pending': { service_token: 'Enter a service token first' },
        },
      },
    } as JsonSchema,
    { account_id: 'acct_1' },
  );
  expect(
    screen.getByRole('combobox', { name: 'Account: acct_1' }),
  ).toBeDisabled();
  expect(screen.getByText('acct_1')).toBeInTheDocument();
});

test('a field never waits for its own value', () => {
  renderForm({
    type: 'object',
    properties: {
      mode: {
        type: 'string',
        title: 'Mode',
        'x-dynamic': true,
        'x-dependsOn': ['mode'],
        'x-pending': { mode: 'Waiting' },
      },
    },
  } as JsonSchema);
  expect(screen.getByRole('textbox', { name: 'Mode' })).toBeEnabled();
});

test('a pending list names the first missing input', () => {
  renderForm(
    {
      type: 'object',
      properties: {
        service_token: { type: 'string', title: 'Service token' },
        project_id: {
          type: 'string',
          title: 'Project',
          'x-dynamic': true,
          'x-dependsOn': ['service_token', 'account_id'],
          'x-pending': {
            service_token: 'Enter a service token first',
            account_id: 'Select an account first',
          },
        },
      },
    } as JsonSchema,
    { service_token: 'synthetic' },
  );
  expect(screen.getByText('Select an account first')).toBeInTheDocument();
});
