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
  DataMask,
  DataMaskStateWithId,
  Divider,
  Filter,
  NativeFilterType,
} from '@superset-ui/core';
import {
  canHideWhenEmpty,
  excludeEmptyHiddenFilters,
  isHideWhenEmptyEnabled,
} from './utils';

const makeFilter = (
  id: string,
  overrides: Partial<Filter> & { dataMask?: DataMask } = {},
): Filter =>
  ({
    id,
    name: id,
    type: NativeFilterType.NativeFilter,
    filterType: 'filter_select',
    controlValues: { hideWhenEmpty: true },
    targets: [],
    defaultDataMask: {},
    cascadeParentIds: [],
    scope: { rootPath: [], excluded: [] },
    ...overrides,
  }) as Filter;

const divider = {
  id: 'NATIVE_FILTER_DIVIDER-1',
  type: NativeFilterType.Divider,
  title: 'Divider',
  description: '',
} as Divider;

const visibleIds = (
  filters: (Filter | Divider)[],
  emptyFilterIds: ReadonlySet<string>,
  appliedDataMask: DataMaskStateWithId = {},
) =>
  excludeEmptyHiddenFilters(filters, emptyFilterIds, appliedDataMask).map(
    ({ id }) => id,
  );

test('the option is only enabled on select filters', () => {
  expect(isHideWhenEmptyEnabled('filter_select', { hideWhenEmpty: true })).toBe(
    true,
  );
  expect(isHideWhenEmptyEnabled('filter_select', {})).toBe(false);
  expect(isHideWhenEmptyEnabled('filter_range', { hideWhenEmpty: true })).toBe(
    false,
  );
  expect(isHideWhenEmptyEnabled(undefined, undefined)).toBe(false);
});

test('returns the same array when no filter has empty options', () => {
  const filters = [makeFilter('a')];

  expect(excludeEmptyHiddenFilters(filters, new Set(), {})).toBe(filters);
});

test('hides a select filter with the option on whose options are empty', () => {
  const filters = [makeFilter('a'), makeFilter('b')];

  expect(visibleIds(filters, new Set(['a']))).toEqual(['b']);
});

test('keeps a filter with empty options when the option is off', () => {
  const filters = [
    makeFilter('a', { controlValues: { hideWhenEmpty: false } }),
  ];

  expect(visibleIds(filters, new Set(['a']))).toEqual(['a']);
});

test('keeps a non-select filter even when the option is set', () => {
  const filters = [makeFilter('a', { filterType: 'filter_range' })];

  expect(visibleIds(filters, new Set(['a']))).toEqual(['a']);
});

test('keeps dividers', () => {
  const filters = [divider, makeFilter('a')];

  expect(visibleIds(filters, new Set(['a']))).toEqual([divider.id]);
});

test.each([
  [
    'it is required',
    { controlValues: { hideWhenEmpty: true, enableEmptyFilter: true } },
  ],
  [
    'it selects its first value by default',
    { controlValues: { hideWhenEmpty: true, defaultToFirstItem: true } },
  ],
  [
    'it has a default value',
    { defaultDataMask: { filterState: { value: ['US'] } } },
  ],
  ['it has a selected value', { dataMask: { filterState: { value: ['US'] } } }],
])('never hides a filter that could still filter: %s', (_, overrides) => {
  const filter = makeFilter('a', overrides as Partial<Filter>);

  expect(canHideWhenEmpty(filter, undefined)).toBe(false);
  expect(visibleIds([filter], new Set(['a']))).toEqual(['a']);
});

test('keeps a filter whose applied value still filters after its selection is cleared', () => {
  const filter = makeFilter('a', {
    dataMask: { filterState: { value: null } },
  });
  const appliedDataMask = {
    a: { id: 'a', filterState: { value: ['US'] } },
    b: { id: 'b', filterState: { value: ['CA'] } },
  };

  expect(canHideWhenEmpty(filter, appliedDataMask.a)).toBe(false);
  expect(visibleIds([filter], new Set(['a']), appliedDataMask)).toEqual(['a']);
});

test("another filter's applied value does not keep a filter visible", () => {
  const appliedDataMask = { b: { id: 'b', filterState: { value: ['CA'] } } };

  expect(
    visibleIds([makeFilter('a')], new Set(['a']), appliedDataMask),
  ).toEqual([]);
});

test('an empty default, selection or applied value does not keep the filter visible', () => {
  const filter = makeFilter('a', {
    defaultDataMask: { filterState: { value: null } },
    dataMask: { filterState: { value: [] } },
  });

  expect(canHideWhenEmpty(filter, { filterState: { value: null } })).toBe(true);
  expect(canHideWhenEmpty(filter, undefined)).toBe(true);
});
