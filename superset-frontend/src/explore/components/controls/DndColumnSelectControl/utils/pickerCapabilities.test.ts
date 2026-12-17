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
import {
  allowsAdhocMetrics,
  getColumnPickerCapabilities,
} from './pickerCapabilities';

test('semantic view without the adhoc-expressions feature is Saved-only', () => {
  expect(
    getColumnPickerCapabilities({
      type: 'semantic_view',
      semantic_view_features: [],
    }),
  ).toEqual({
    dimensionClassification: 'saved',
    disabledModes: ['simple', 'sqlExpression'],
    showCompatibilityFailure: true,
  });
});

test('semantic view declaring the reserved adhoc-expressions feature is Saved-only', () => {
  expect(
    getColumnPickerCapabilities({
      type: 'semantic_view',
      semantic_view_features: ['ADHOC_COLUMN_EXPRESSIONS'],
    }),
  ).toEqual({
    dimensionClassification: 'saved',
    disabledModes: ['simple', 'sqlExpression'],
    showCompatibilityFailure: true,
  });
});

test('unknown feature strings are ignored', () => {
  expect(
    getColumnPickerCapabilities({
      type: 'semantic_view',
      semantic_view_features: ['SOME_FUTURE_FEATURE'],
    }),
  ).toEqual({
    dimensionClassification: 'saved',
    disabledModes: ['simple', 'sqlExpression'],
    showCompatibilityFailure: true,
  });

  expect(
    getColumnPickerCapabilities({
      type: 'semantic_view',
      semantic_view_features: [
        'ADHOC_COLUMN_EXPRESSIONS',
        'SOME_FUTURE_FEATURE',
      ],
    }),
  ).toEqual({
    dimensionClassification: 'saved',
    disabledModes: ['simple', 'sqlExpression'],
    showCompatibilityFailure: true,
  });
});

test('semantic view without feature metadata is Saved-only', () => {
  expect(getColumnPickerCapabilities({ type: 'semantic_view' })).toEqual({
    dimensionClassification: 'saved',
    disabledModes: ['simple', 'sqlExpression'],
    showCompatibilityFailure: true,
  });
});

test('non-semantic datasources produce default capabilities', () => {
  expect(getColumnPickerCapabilities({ type: 'table' })).toEqual({
    dimensionClassification: 'expression',
    disabledModes: [],
    showCompatibilityFailure: false,
  });
});

test('absent datasource metadata produces default capabilities', () => {
  expect(getColumnPickerCapabilities(undefined)).toEqual({
    dimensionClassification: 'expression',
    disabledModes: [],
    showCompatibilityFailure: false,
  });
  expect(getColumnPickerCapabilities(null)).toEqual({
    dimensionClassification: 'expression',
    disabledModes: [],
    showCompatibilityFailure: false,
  });
});

test('old server metadata leaves operation fallback to the caller', () => {
  expect(getColumnPickerCapabilities().operations).toBeUndefined();
  expect(
    getColumnPickerCapabilities({ capabilities: {} }).operations,
  ).toBeUndefined();
});

test('the existing adapter preserves explicit empty operations', () => {
  expect(
    getColumnPickerCapabilities({
      type: 'semantic_view',
      capabilities: { operations: [] },
    }).operations ?? ['RAW_ROWS'],
  ).toEqual([]);
});

test('operation projection accepts the five known names and ignores unknown values', () => {
  expect(
    getColumnPickerCapabilities({
      capabilities: {
        operations: [
          'ADHOC_METRICS',
          'FILTERED_ROWS',
          'RAW_ROWS',
          'ROW_SAMPLE',
          'SQL_HANDOFF',
          'future_operation',
          7,
        ],
      },
    }).operations,
  ).toEqual([
    'ADHOC_METRICS',
    'FILTERED_ROWS',
    'RAW_ROWS',
    'ROW_SAMPLE',
    'SQL_HANDOFF',
  ]);
});

test.each([null, true, 'RAW_ROWS', { RAW_ROWS: true }])(
  'malformed explicit operations %p do not become legacy fallback',
  operations => {
    expect(
      getColumnPickerCapabilities({ capabilities: { operations } })
        .operations ?? ['RAW_ROWS'],
    ).toEqual([]);
  },
);

test.each([
  [
    'a dataset declaring ADHOC_METRICS',
    'table',
    ['RAW_ROWS', 'ADHOC_METRICS'],
    true,
  ],
  ['a semantic view declaring no operations', 'semantic_view', [], false],
  ['a dataset declaring no operations', 'table', [], false],
  ['a source declaring only unknown operations', 'table', ['FUTURE_OP'], false],
  [
    'unknown names next to ADHOC_METRICS',
    'table',
    ['FUTURE_OP', 'ADHOC_METRICS'],
    true,
  ],
  [
    'a semantic view declaring ADHOC_METRICS',
    'semantic_view',
    ['ADHOC_METRICS'],
    true,
  ],
  ['a malformed operations value', 'table', 'ADHOC_METRICS', false],
])('adhoc metrics for %s', (_label, type, operations, expected) => {
  expect(allowsAdhocMetrics({ type, capabilities: { operations } })).toBe(
    expected,
  );
});

test.each([
  ['dataset', 'table', true],
  ['semantic view', 'semantic_view', false],
  ['query', 'query', true],
])(
  'adhoc metrics fall back to the source kind for a %s without operations',
  (_label, type, expected) => {
    expect(allowsAdhocMetrics({ type })).toBe(expected);
    expect(allowsAdhocMetrics({ type, capabilities: {} })).toBe(expected);
  },
);

test('adhoc metrics are allowed when no datasource is loaded', () => {
  expect(allowsAdhocMetrics(undefined)).toBe(true);
});
