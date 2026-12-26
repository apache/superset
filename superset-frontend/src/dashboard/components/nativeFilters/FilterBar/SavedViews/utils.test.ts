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
import type { DataMaskStateWithId, Filters } from '@superset-ui/core';
import type { SavedView } from './types';
import {
  getDataMaskForView,
  getNativeFilterSelections,
  hasChangesFromView,
  isNameTaken,
  summarizeSelections,
  trimName,
} from './utils';

const filters = {
  'NATIVE_FILTER-region': {
    id: 'NATIVE_FILTER-region',
    name: 'Region',
    type: 'NATIVE_FILTER',
    filterType: 'filter_select',
    controlValues: {},
    defaultDataMask: { filterState: { value: ['EMEA'] } },
  },
  'NATIVE_FILTER-quarter': {
    id: 'NATIVE_FILTER-quarter',
    name: 'Quarter',
    type: 'NATIVE_FILTER',
    filterType: 'filter_select',
    controlValues: {},
    defaultDataMask: {},
  },
  'DIVIDER-1': { id: 'DIVIDER-1', type: 'DIVIDER', title: 'Section' },
} as unknown as Filters;

const view = (dataMask: SavedView['data_mask']): SavedView => ({
  id: 'view-1',
  name: 'APAC weekly',
  is_default: false,
  data_mask: dataMask,
  filter_names: {},
  changed_on: null,
});

test('getNativeFilterSelections keeps only native filters', () => {
  const dataMask = {
    'NATIVE_FILTER-region': {
      id: 'NATIVE_FILTER-region',
      filterState: { value: ['APAC'] },
      extraFormData: { filters: [{ col: 'region', op: 'IN', val: ['APAC'] }] },
    },
    'DIVIDER-1': { id: 'DIVIDER-1', filterState: {} },
    '123': { id: '123', extraFormData: { filters: [] }, filterState: {} },
  } as unknown as DataMaskStateWithId;

  expect(getNativeFilterSelections(filters, dataMask)).toEqual({
    'NATIVE_FILTER-region': {
      filterState: { value: ['APAC'] },
      extraFormData: { filters: [{ col: 'region', op: 'IN', val: ['APAC'] }] },
      ownState: {},
    },
  });
});

test('getDataMaskForView falls back to each filter default', () => {
  const masks = getDataMaskForView(filters, {
    'NATIVE_FILTER-quarter': { filterState: { value: ['Q4'] } },
  });

  expect(masks['NATIVE_FILTER-region'].filterState).toEqual({
    value: ['EMEA'],
  });
  expect(masks['NATIVE_FILTER-quarter'].filterState).toEqual({
    value: ['Q4'],
  });
  expect(Object.keys(masks)).toEqual([
    'NATIVE_FILTER-region',
    'NATIVE_FILTER-quarter',
  ]);
});

test('an explicitly cleared saved selection never substitutes the dashboard default', () => {
  const masks = getDataMaskForView(filters, {
    'NATIVE_FILTER-region': {
      extraFormData: {},
      filterState: { value: [] },
    },
  });
  expect(masks['NATIVE_FILTER-region'].filterState?.value).toEqual([]);
  expect(masks['NATIVE_FILTER-region'].extraFormData).toEqual({});
});

test('getDataMaskForView with no selections gives the dashboard default', () => {
  const masks = getDataMaskForView(filters, {});
  expect(masks['NATIVE_FILTER-region'].filterState).toEqual({
    value: ['EMEA'],
  });
  expect(masks['NATIVE_FILTER-quarter'].filterState).toEqual({});
});

test('hasChangesFromView compares applied values with the view', () => {
  const applied = {
    'NATIVE_FILTER-region': { id: 'r', filterState: { value: ['APAC'] } },
    'NATIVE_FILTER-quarter': { id: 'q', filterState: { value: null } },
  } as unknown as DataMaskStateWithId;
  const apac = view({
    'NATIVE_FILTER-region': { filterState: { value: ['APAC'] } },
  });

  expect(hasChangesFromView(filters, applied, apac.data_mask)).toBe(false);
  // Against the dashboard default, APAC differs from EMEA.
  expect(hasChangesFromView(filters, applied, null)).toBe(true);
  expect(
    hasChangesFromView(
      filters,
      {
        ...applied,
        'NATIVE_FILTER-quarter': { id: 'q', filterState: { value: ['Q1'] } },
      } as DataMaskStateWithId,
      apac.data_mask,
    ),
  ).toBe(true);
});

test('hasChangesFromView ignores filters that select their first value', () => {
  const firstItem = {
    ...filters,
    'NATIVE_FILTER-quarter': {
      ...filters['NATIVE_FILTER-quarter'],
      controlValues: { defaultToFirstItem: true },
    },
  } as unknown as Filters;
  const applied = {
    'NATIVE_FILTER-region': { id: 'r', filterState: { value: ['EMEA'] } },
    'NATIVE_FILTER-quarter': { id: 'q', filterState: { value: ['Q1'] } },
  } as unknown as DataMaskStateWithId;

  expect(hasChangesFromView(firstItem, applied, null)).toBe(false);
});

test('a first-item filter can change away from an explicitly empty saved selection', () => {
  const firstItem = {
    ...filters,
    'NATIVE_FILTER-quarter': {
      ...filters['NATIVE_FILTER-quarter'],
      controlValues: { defaultToFirstItem: true },
    },
  } as unknown as Filters;
  const applied = {
    'NATIVE_FILTER-region': { id: 'r', filterState: { value: ['EMEA'] } },
    'NATIVE_FILTER-quarter': { id: 'q', filterState: { value: ['Q1'] } },
  } as DataMaskStateWithId;
  expect(
    hasChangesFromView(firstItem, applied, {
      'NATIVE_FILTER-quarter': { filterState: { value: null } },
    }),
  ).toBe(true);
});

test('summarizeSelections names filters and skips empty ones', () => {
  expect(
    summarizeSelections(
      {
        'NATIVE_FILTER-region': { filterState: { value: ['EMEA', 'APAC'] } },
        'NATIVE_FILTER-quarter': { filterState: { value: null } },
        'NATIVE_FILTER-gone': { filterState: { value: ['Hardware'] } },
      },
      filters,
      { 'NATIVE_FILTER-gone': 'Product line' },
    ),
  ).toBe('Region: EMEA, APAC · Product line: Hardware');
  expect(summarizeSelections({}, filters)).toBe('No filters selected');
});

test('isNameTaken ignores case, spacing and the view being renamed', () => {
  const views = [view({})];
  expect(isNameTaken(views, ' apac WEEKLY ')).toBe(true);
  expect(isNameTaken(views, 'APAC weekly', 'view-1')).toBe(false);
  expect(isNameTaken(views, 'EMEA')).toBe(false);
});

test('isNameTaken folds non-ASCII case like the server', () => {
  const views = [
    { ...view({}), name: 'Straße' },
    { ...view({}), id: 'view-2', name: 'Été' },
  ];
  expect(isNameTaken(views, 'été')).toBe(true);
  expect(isNameTaken(views, 'STRASSE')).toBe(true);
  expect(isNameTaken(views, 'STRASSE', 'view-1')).toBe(false);
});

test('isNameTaken keeps dotless i distinct from I like the server', () => {
  // Python: 'ı'.casefold() != 'I'.casefold(), so the server accepts both.
  expect(isNameTaken([{ ...view({}), name: 'I' }], 'ı')).toBe(false);
  expect(isNameTaken([{ ...view({}), name: 'ı' }], 'I')).toBe(false);
  expect(isNameTaken([{ ...view({}), name: 'ı' }], 'ı')).toBe(true);
  expect(isNameTaken([{ ...view({}), name: 'I' }], 'i')).toBe(true);
  expect(isNameTaken([{ ...view({}), name: 'Straße' }], 'STRASSE')).toBe(true);
  expect(isNameTaken([{ ...view({}), name: 'Σ' }], 'ς')).toBe(true);
});

// Expected results come from the server's rule, evaluated in Python as
// `a.strip().casefold() == b.strip().casefold()`.
test.each<[string, string, boolean]>([
  ['\u1E9E', 'SS', true],
  ['\u1E9E', '\u00DF', true],
  ['STRA\u1E9EE', 'Stra\u00DFe', true],
  ['view', 'view\u0085', true],
  ['view', 'view\u001C', true],
  ['view', 'view\u001D', true],
  ['view', 'view\u001E', true],
  ['view', 'view\u001F', true],
  ['\uFEFFview\uFEFF', 'view', false],
  ['Stra\u00DFe', 'STRASSE', true],
  ['stra\u00DFe', 'STRASSE', true],
  ['\u00DF', 'ss', true],
  ['\u03A3', '\u03C2', true],
  ['\u03C3', '\u03C2', true],
  ['\u039F\u0394\u039F\u03A3', '\u03BF\u03B4\u03BF\u03C2', true],
  ['\u039F\u0394\u039F\u03A3', '\u03BF\u03B4\u03BF\u03C3', true],
  ['\uFB01', 'fi', true],
  ['\uFB03', 'ffi', true],
  ['\uFB01', '\uFB03', false],
  ['I', '\u0131', false],
  ['I', 'i', true],
  ['\u0130', 'i', false],
  ['\u0130', 'i\u0307', true],
  ['\u0131', '\u0131', true],
  ['view', '\u00A0view\u00A0', true],
  ['view', ' view ', true],
  ['view', '\u3000view\u2003', true],
  ['\u00C9t\u00E9', '\u00E9t\u00E9', true],
  ['view', 'view\u200B', false],
  ['view', 'view\u200E', false],
  ['a\u0009b', 'a b', false],
  ['view', 'view\u2028', true],
  ['view', 'view\u180E', false],
])('isNameTaken(%j, %j) matches the server: %s', (a, b, duplicate) => {
  expect(isNameTaken([{ ...view({}), name: a }], b)).toBe(duplicate);
  expect(isNameTaken([{ ...view({}), name: b }], a)).toBe(duplicate);
});

test('trimName strips exactly what Python str.strip() strips', () => {
  // Python's str.isspace() set, which includes U+001C-U+001F and U+0085.
  const pythonWhitespace =
    '\u0009\u000A\u000B\u000C\u000D\u001C\u001D\u001E\u001F\u0020\u0085\u00A0\u1680' +
    '\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200A' +
    '\u2028\u2029\u202F\u205F\u3000';
  expect(trimName(`${pythonWhitespace}view${pythonWhitespace}`)).toBe('view');
  // Python does not strip a byte order mark or a zero-width space.
  expect(trimName('\uFEFFview\uFEFF')).toBe('\uFEFFview\uFEFF');
  expect(trimName('\u200Bview\u200B')).toBe('\u200Bview\u200B');
  expect(trimName(' a  b ')).toBe('a  b');
});

test('hasChangesFromView detects changed query semantics with unchanged values', () => {
  const baseline = {
    'NATIVE_FILTER-region': {
      filterState: { value: ['EMEA'] },
      extraFormData: {
        filters: [{ col: 'region', op: 'IN' as const, val: ['EMEA'] }],
      },
    },
  };
  const applied = {
    'NATIVE_FILTER-region': {
      id: 'NATIVE_FILTER-region',
      ...baseline['NATIVE_FILTER-region'],
      extraFormData: {
        filters: [{ col: 'region', op: 'NOT IN' as const, val: ['EMEA'] }],
      },
    },
  };
  expect(hasChangesFromView(filters, applied, baseline)).toBe(true);
});

test('hasChangesFromView distinguishes adjacent BigInt selections', () => {
  const id = 'NATIVE_FILTER-region';
  const mask = (digits: string) =>
    ({
      [id]: { id, filterState: { value: [BigInt(digits)] } },
    }) as unknown as DataMaskStateWithId;
  const current = mask('9007199254740993');
  expect(hasChangesFromView(filters, current, mask('9007199254740993'))).toBe(
    false,
  );
  expect(hasChangesFromView(filters, current, mask('9007199254740992'))).toBe(
    true,
  );
});
