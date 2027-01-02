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
import type { JsonSchema, UISchemaElement } from '@jsonforms/core';

import {
  stableSerialize,
  initializeAnyOptions,
  areDependenciesSatisfied,
  sanitizeSchema,
  buildUiSchema,
  getDynamicDependencies,
  serializeDependencyValues,
  multiEnumEntry,
  enumNamesEntry,
} from './jsonFormsHelpers';

const control = {
  type: 'Control',
  scope: '#',
} as unknown as UISchemaElement;
const ctx = { rootSchema: {} as JsonSchema, config: {} };

test('areDependenciesSatisfied returns true for present dependency values', () => {
  expect(
    areDependenciesSatisfied(['database', 'schema'], {
      database: 'examples',
      schema: 'public',
    }),
  ).toBe(true);
});

test('areDependenciesSatisfied treats empty object dependencies as unsatisfied', () => {
  expect(
    areDependenciesSatisfied(['auth'], {
      auth: {},
    }),
  ).toBe(false);
});

test('areDependenciesSatisfied uses schema defaults for untouched fields', () => {
  const schema: JsonSchema = {
    type: 'object',
    properties: {
      database: {
        type: 'string',
        default: 'analytics',
      },
    },
  };

  expect(areDependenciesSatisfied(['database'], {}, schema)).toBe(true);
});

test('sanitizeSchema removes empty enums and preserves other properties', () => {
  const schema: JsonSchema = {
    type: 'object',
    properties: {
      environment: {
        type: 'string',
        enum: [],
      },
      warehouse: {
        type: 'string',
        enum: ['xsmall', 'small'],
      },
    },
  };

  const sanitized = sanitizeSchema(schema);
  const sanitizedProperties =
    (sanitized.properties as Record<string, JsonSchema>) ?? {};

  expect(sanitizedProperties.environment?.enum).toBeUndefined();
  expect(sanitizedProperties.warehouse?.enum).toEqual(['xsmall', 'small']);
});

test('buildUiSchema respects x-propertyOrder and includes placeholders/tooltips', () => {
  const schema = {
    type: 'object',
    properties: {
      database: {
        type: 'string',
        description: 'Target database',
        examples: ['examples'],
      },
      schema: {
        type: 'string',
      },
    },
    'x-propertyOrder': ['schema', 'database'],
  } as JsonSchema;

  const uiSchema = buildUiSchema(schema) as {
    type: string;
    elements: Array<Record<string, unknown>>;
  };

  expect(uiSchema.type).toBe('VerticalLayout');
  expect(uiSchema.elements[0].scope).toBe('#/properties/schema');
  expect(uiSchema.elements[1].scope).toBe('#/properties/database');
  expect(uiSchema.elements[1].options).toEqual({
    placeholderText: 'e.g. examples',
  });
  expect(uiSchema.elements[1].formItemProps).toEqual({
    tooltip: 'Target database',
  });
});

type UiNode = {
  type: string;
  scope?: string;
  elements?: UiNode[];
  options?: Record<string, unknown>;
  formItemProps?: Record<string, unknown>;
};
const elementsOf = (ui: UISchemaElement | undefined) =>
  (ui as unknown as UiNode).elements ?? [];
const columnsOf = (node: UiNode) =>
  (node as { layoutProps?: { columns: number } }).layoutProps?.columns;

test('buildUiSchema groups x-row fields and moves x-advanced fields last', () => {
  const schema = {
    type: 'object',
    properties: {
      role: { type: 'string', 'x-row': 'compute' },
      host: { type: 'string', 'x-advanced': true },
      account: { type: 'string' },
      warehouse: { type: 'string', 'x-row': 'compute' },
      port: { type: 'integer', 'x-advanced': true, 'x-row': 'endpoint' },
      path: { type: 'string', 'x-advanced': true, 'x-row': 'endpoint' },
    },
  } as JsonSchema;

  const elements = elementsOf(buildUiSchema(schema));

  // Schema order is kept; a row sits where its first field is.
  expect(elements.map(element => element.scope ?? element.type)).toEqual([
    'HorizontalLayout',
    '#/properties/account',
    'Group',
  ]);
  expect(elementsOf(elements[0] as UISchemaElement).map(e => e.scope)).toEqual([
    '#/properties/role',
    '#/properties/warehouse',
  ]);
  expect(elementsOf(elements[0] as UISchemaElement).map(columnsOf)).toEqual([
    12, 12,
  ]);
  expect(elements[2].options?.advanced).toBe(true);
  const advanced = elementsOf(elements[2] as UISchemaElement);
  expect(advanced.map(e => e.scope ?? e.type)).toEqual([
    '#/properties/host',
    'HorizontalLayout',
  ]);
  expect(elementsOf(advanced[1] as UISchemaElement).map(e => e.scope)).toEqual([
    '#/properties/port',
    '#/properties/path',
  ]);
});

test('buildUiSchema renders a single-field row as a plain control', () => {
  const schema = {
    type: 'object',
    properties: { account: { type: 'string', 'x-row': 'alone' } },
  } as JsonSchema;
  expect(elementsOf(buildUiSchema(schema))).toEqual([
    { type: 'Control', scope: '#/properties/account' },
  ]);
});

test('buildUiSchema adds no advanced section when no field asks for one', () => {
  const schema = {
    type: 'object',
    properties: { account: { type: 'string' } },
  } as JsonSchema;
  expect(elementsOf(buildUiSchema(schema)).some(e => e.type === 'Group')).toBe(
    false,
  );
});

test('buildUiSchema keeps visible help only for fields that need it', () => {
  const schema = {
    type: 'object',
    properties: {
      key: { type: 'string', description: 'Paste it', 'x-input-type': 'pem' },
      region: {
        type: 'string',
        description: 'Shown below the field',
        'x-help-visible': true,
      },
      user: { type: 'string', description: 'In a tooltip' },
    },
  } as JsonSchema;
  const elements = elementsOf(buildUiSchema(schema));
  expect(elements[0].formItemProps).toEqual({ extra: 'Paste it' });
  expect(elements[0].options?.tooltip).toBeUndefined();
  expect(elements[1].formItemProps).toEqual({ extra: 'Shown below the field' });
  expect(elements[2].formItemProps).toEqual({ tooltip: 'In a tooltip' });
});

test('buildUiSchema drops the tooltip when x-tooltip is false', () => {
  const schema = {
    type: 'object',
    properties: {
      username: {
        type: 'string',
        description: 'The username.',
        'x-tooltip': false,
      },
    },
  } as JsonSchema;
  const [element] = elementsOf(buildUiSchema(schema));
  expect(element.formItemProps).toBeUndefined();
});

test('buildUiSchema shares a three-field row evenly', () => {
  const schema = {
    type: 'object',
    properties: {
      a: { type: 'string', 'x-row': 'r' },
      b: { type: 'string', 'x-row': 'r' },
      c: { type: 'string', 'x-row': 'r' },
    },
  } as JsonSchema;
  const [row] = elementsOf(buildUiSchema(schema));
  expect(elementsOf(row as UISchemaElement).map(columnsOf)).toEqual([8, 8, 8]);
});

test('buildUiSchema keeps a hidden const so its value is still written', () => {
  const schema = {
    type: 'object',
    properties: {
      kind: { const: 'token', 'x-hidden': true },
      token: { type: 'string' },
    },
  } as JsonSchema;
  expect(
    elementsOf(buildUiSchema(schema)).map(element => element.scope),
  ).toEqual(['#/properties/kind', '#/properties/token']);
});

test('buildUiSchema leaves x-hidden fields out of the form', () => {
  const schema = {
    type: 'object',
    properties: {
      token: { type: 'string' },
      query_max_pages: { type: 'integer', 'x-hidden': true },
    },
  } as JsonSchema;
  expect(
    elementsOf(buildUiSchema(schema)).map(element => element.scope),
  ).toEqual(['#/properties/token']);
});

test('getDynamicDependencies extracts x-dynamic dependency mapping', () => {
  const schema = {
    type: 'object',
    properties: {
      schema: {
        type: 'string',
        'x-dynamic': true,
        'x-dependsOn': ['database'],
      },
      database: {
        type: 'string',
      },
      warehouse: {
        type: 'string',
        'x-dynamic': true,
      },
    },
  } as JsonSchema;

  expect(getDynamicDependencies(schema)).toEqual({ schema: ['database'] });
});

test('serializeDependencyValues is stable and sorted by key', () => {
  const dynamicDeps = {
    schema: ['database'],
    role: ['warehouse', 'database'],
  };

  const data = {
    warehouse: 'compute_wh',
    database: 'analytics',
    ignored: 'x',
  };

  expect(serializeDependencyValues(dynamicDeps, data)).toBe(
    JSON.stringify({ database: 'analytics', warehouse: 'compute_wh' }),
  );
});

test('multiEnumEntry.tester matches array schemas with non-empty items.enum', () => {
  const schema = {
    type: 'array',
    items: { enum: ['a', 'b'] },
  } as unknown as JsonSchema;
  expect(multiEnumEntry.tester(control, schema, ctx)).toBe(35);
});

test.each([
  ['empty items.enum', { type: 'array', items: { enum: [] } }],
  ['items without enum', { type: 'array', items: { type: 'string' } }],
  ['array without items', { type: 'array' }],
  ['scalar enum', { type: 'string', enum: ['a', 'b'] }],
])('multiEnumEntry.tester does not match %s', (_label, schema) => {
  expect(multiEnumEntry.tester(control, schema as JsonSchema, ctx)).toBe(-1);
});

test('enumNamesEntry.tester matches scalar enum with x-enumNames', () => {
  const schema = {
    type: 'string',
    enum: ['a', 'b'],
    'x-enumNames': ['Alpha', 'Beta'],
  } as JsonSchema;
  expect(enumNamesEntry.tester(control, schema, ctx)).toBe(5);
});

test('enumNamesEntry.tester does not match array schemas (multiEnum owns those)', () => {
  const schema = {
    type: 'array',
    items: { enum: ['a'], 'x-enumNames': ['Alpha'] },
    'x-enumNames': ['Alpha'],
  } as JsonSchema;
  expect(enumNamesEntry.tester(control, schema, ctx)).toBe(-1);
});

test('stableSerialize ignores object key order', () => {
  const a = { properties: { m: { enum: ['x', 'y'] }, d: { type: 'array' } } };
  const b = { properties: { d: { type: 'array' }, m: { enum: ['x', 'y'] } } };
  expect(stableSerialize(a)).toEqual(stableSerialize(b));
});

test('stableSerialize keeps array order significant', () => {
  // x-propertyOrder / enum ordering can be meaningful, so reordered arrays
  // must NOT compare equal.
  expect(stableSerialize({ enum: ['a', 'b'] })).not.toEqual(
    stableSerialize({ enum: ['b', 'a'] }),
  );
});

test('stableSerialize preserves __proto__ keys from parsed payloads', () => {
  // A plain-object accumulator would treat __proto__ as a prototype
  // assignment and drop it, making two different schemas compare equal.
  const withProto = JSON.parse('{"properties":{"b":1},"__proto__":{"a":1}}');
  const without = JSON.parse('{"properties":{"b":1}}');
  expect(stableSerialize(withProto)).not.toEqual(stableSerialize(without));
});

test('Any initialization preserves all stored pairs and only defaults absent values', () => {
  const schema = {
    properties: {
      database: {
        type: 'string',
        'x-dynamic': true,
        'x-anyOption': { label: 'Any database' },
        'x-allowCustomValue': true,
        'x-pairedFlag': 'changeable',
      },
      changeable: { type: 'boolean' },
    },
  } as JsonSchema;
  for (const database of ['', 'X']) {
    for (const changeable of [false, true]) {
      const data = { database, changeable };
      expect(initializeAnyOptions(schema, data)).toBe(data);
    }
  }
  expect(initializeAnyOptions(schema, {})).toEqual({
    database: '',
    changeable: true,
  });
});
