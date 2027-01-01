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
  DataMaskStateWithId,
  DataRecordValue,
  DatasourceType,
  Filter,
  FilterState,
} from '@superset-ui/core';
import { renderHook } from '@testing-library/react';
import { createWrapper } from 'spec/helpers/testing-library';
import type { RootState } from 'src/dashboard/types';
import type { ChartRange } from 'src/utils/timeRangeLimits';
import {
  useChartsVerboseMaps,
  checkIsApplyDisabled,
  getApplyState,
  getMissingRequiredFilters,
  checkIsValidateError,
  checkIsMissingRequiredValue,
  clearedCustomizationTarget,
  getAppliedFilterLogPayload,
  getOnlyExtraFormData,
  getFiltersToApply,
  isRequiredFirst,
  limitFailureMessage,
  selectFilterTimeRangeLimits,
  selectFilterTimezone,
  selectServerMarks,
  stripLimitFlags,
} from './utils';

// Factory functions for test data
function createDataMaskEntry(
  id: string,
  overrides: {
    value?: unknown;
    validateStatus?: 'error' | undefined;
    extraFormData?: Record<string, unknown>;
  } = {},
) {
  const { value, validateStatus, extraFormData = {} } = overrides;
  return {
    id,
    filterState: {
      value,
      validateStatus,
    },
    extraFormData,
  };
}

function createFilter(
  id: string,
  overrides: {
    enableEmptyFilter?: boolean;
    controlValues?: Record<string, unknown>;
    name?: string;
    filterType?: string;
  } = {},
): Filter {
  const { enableEmptyFilter, controlValues = {}, name, filterType } = overrides;
  return {
    id,
    ...(name !== undefined && { name }),
    ...(filterType !== undefined && { filterType }),
    controlValues: {
      ...(enableEmptyFilter !== undefined && { enableEmptyFilter }),
      ...controlValues,
    },
  } as unknown as Filter;
}

function createExtraFormDataWithFilter(
  col: string,
  val: DataRecordValue[],
  op: 'IN' | 'NOT IN' = 'IN',
) {
  return {
    filters: [{ col, op, val }],
  };
}

// getOnlyExtraFormData tests
test('getOnlyExtraFormData extracts extraFormData from all filters when no filterIds provided', () => {
  const dataMask: DataMaskStateWithId = {
    'filter-1': {
      id: 'filter-1',
      filterState: { value: ['CA'] },
      extraFormData: { filters: [{ col: 'state', op: 'IN', val: ['CA'] }] },
    },
    'filter-2': {
      id: 'filter-2',
      filterState: { value: ['NY'] },
      extraFormData: { filters: [{ col: 'city', op: 'IN', val: ['NY'] }] },
    },
  };

  const result = getOnlyExtraFormData(dataMask);

  expect(result).toEqual({
    'filter-1': { filters: [{ col: 'state', op: 'IN', val: ['CA'] }] },
    'filter-2': { filters: [{ col: 'city', op: 'IN', val: ['NY'] }] },
  });
});

test('getOnlyExtraFormData only extracts extraFormData for specified filterIds', () => {
  const dataMask: DataMaskStateWithId = {
    'filter-1': {
      id: 'filter-1',
      filterState: { value: ['CA'] },
      extraFormData: { filters: [{ col: 'state', op: 'IN', val: ['CA'] }] },
    },
    'filter-2': {
      id: 'filter-2',
      filterState: { value: ['NY'] },
      extraFormData: { filters: [{ col: 'city', op: 'IN', val: ['NY'] }] },
    },
    'filter-3': {
      id: 'filter-3',
      filterState: { value: ['Product'] },
      extraFormData: {
        filters: [{ col: 'product', op: 'IN', val: ['Product'] }],
      },
    },
  };

  const filterIds = new Set(['filter-1', 'filter-3']);
  const result = getOnlyExtraFormData(dataMask, filterIds);

  expect(result).toEqual({
    'filter-1': { filters: [{ col: 'state', op: 'IN', val: ['CA'] }] },
    'filter-3': { filters: [{ col: 'product', op: 'IN', val: ['Product'] }] },
  });
  expect(result).not.toHaveProperty('filter-2');
});

test('getOnlyExtraFormData returns empty object when filterIds is empty set', () => {
  const dataMask: DataMaskStateWithId = {
    'filter-1': {
      id: 'filter-1',
      filterState: { value: ['CA'] },
      extraFormData: { filters: [{ col: 'state', op: 'IN', val: ['CA'] }] },
    },
  };

  const filterIds = new Set<string>();
  const result = getOnlyExtraFormData(dataMask, filterIds);

  expect(result).toEqual({});
});

// checkIsValidateError tests
test('checkIsValidateError returns true when no filters have validation errors', () => {
  const dataMask: DataMaskStateWithId = {
    'filter-1': createDataMaskEntry('filter-1', { value: ['CA'] }),
    'filter-2': createDataMaskEntry('filter-2', { value: ['NY'] }),
  };

  expect(checkIsValidateError(dataMask)).toBe(true);
});

test('checkIsValidateError returns false when any filter has validation error', () => {
  const dataMask: DataMaskStateWithId = {
    'filter-1': createDataMaskEntry('filter-1', { validateStatus: 'error' }),
    'filter-2': createDataMaskEntry('filter-2', { value: ['NY'] }),
  };

  expect(checkIsValidateError(dataMask)).toBe(false);
});

test('checkIsValidateError handles empty dataMask', () => {
  const dataMask: DataMaskStateWithId = {};
  expect(checkIsValidateError(dataMask)).toBe(true);
});

test('checkIsValidateError handles filters without filterState', () => {
  const dataMask: DataMaskStateWithId = {
    'filter-1': {
      id: 'filter-1',
      extraFormData: {},
    },
  };

  expect(checkIsValidateError(dataMask)).toBe(true);
});

// checkIsMissingRequiredValue tests
test('checkIsMissingRequiredValue returns true for required filter with undefined value', () => {
  const filter = createFilter('test-filter', { enableEmptyFilter: true });
  const filterState: FilterState = { value: undefined };

  expect(checkIsMissingRequiredValue(filter, filterState)).toBe(true);
});

test('checkIsMissingRequiredValue returns true for required filter with null value', () => {
  const filter = createFilter('test-filter', { enableEmptyFilter: true });
  const filterState: FilterState = { value: null };

  expect(checkIsMissingRequiredValue(filter, filterState)).toBe(true);
});

test('checkIsMissingRequiredValue returns true for required filter with [null, null] value', () => {
  // The pair is how a range spells cleared, so the filter has to say it is one;
  // for a select, nulls inside the array are chosen <NULL> values.
  const filter = createFilter('test-filter', {
    enableEmptyFilter: true,
    filterType: 'filter_range',
  });
  const filterState: FilterState = { value: [null, null] };

  expect(checkIsMissingRequiredValue(filter, filterState)).toBe(true);
});

test('checkIsMissingRequiredValue returns true for required filter with empty array value', () => {
  const filter = createFilter('test-filter', { enableEmptyFilter: true });
  const filterState: FilterState = { value: [] };

  expect(checkIsMissingRequiredValue(filter, filterState)).toBe(true);
});

test('checkIsMissingRequiredValue returns false for a partially filled range', () => {
  const filter = createFilter('test-filter', { enableEmptyFilter: true });
  const filterState: FilterState = { value: [null, 70] };

  expect(checkIsMissingRequiredValue(filter, filterState)).toBe(false);
});

test('checkIsMissingRequiredValue returns false for required filter with valid value', () => {
  const filter = createFilter('test-filter', { enableEmptyFilter: true });
  const filterState: FilterState = { value: ['CA'] };

  expect(checkIsMissingRequiredValue(filter, filterState)).toBe(false);
});

test('checkIsMissingRequiredValue returns false for non-required filter with undefined value', () => {
  const filter = createFilter('test-filter', { enableEmptyFilter: false });
  const filterState: FilterState = { value: undefined };

  expect(checkIsMissingRequiredValue(filter, filterState)).toBe(false);
});

test('checkIsMissingRequiredValue returns false when only defaultToFirstItem is set', () => {
  const filter = createFilter('test-filter', {
    enableEmptyFilter: false,
    controlValues: { defaultToFirstItem: true },
  });

  expect(checkIsMissingRequiredValue(filter, { value: null })).toBe(false);
  expect(checkIsMissingRequiredValue(filter, { value: undefined })).toBe(false);
});

test('checkIsMissingRequiredValue returns falsy for filter without controlValues', () => {
  const filter = { id: 'test-filter' } as Filter;
  const filterState: FilterState = { value: undefined };

  expect(checkIsMissingRequiredValue(filter, filterState)).toBeFalsy();
});

test('getApplyState does not name a required filter whose chosen value is NULL', () => {
  // <NULL> is a value a user can pick from a select, so a required filter set
  // to it is satisfied. Only a range spells cleared with nulls.
  const filter = createFilter('filter-1', {
    enableEmptyFilter: true,
    name: 'Channel',
  });
  const dataMaskSelected: DataMaskStateWithId = {
    [filter.id]: {
      id: filter.id,
      filterState: { value: [null] },
      extraFormData: { filters: [{ col: 'channel', op: 'IN', val: [null] }] },
    },
  };
  const dataMaskApplied: DataMaskStateWithId = {
    [filter.id]: {
      id: filter.id,
      filterState: { value: ['Paid Search'] },
      extraFormData: createExtraFormDataWithFilter('channel', ['Paid Search']),
    },
  };

  const { isDisabled, missingRequiredFilters } = getApplyState(
    dataMaskSelected,
    dataMaskApplied,
    [filter],
    [filter],
  );
  expect(missingRequiredFilters).toEqual([]);
  expect(isDisabled).toBe(false);
});

test('getApplyState does not name a required first-item filter whose chosen value is NULL', () => {
  // Seeding the first option can seed <NULL> when that is the first one.
  const filter = createFilter('filter-1', {
    enableEmptyFilter: true,
    controlValues: { defaultToFirstItem: true },
    name: 'Channel',
  });
  const dataMaskSelected: DataMaskStateWithId = {
    [filter.id]: {
      id: filter.id,
      filterState: { value: [null] },
      extraFormData: { filters: [{ col: 'channel', op: 'IN', val: [null] }] },
    },
  };
  const dataMaskApplied: DataMaskStateWithId = {
    [filter.id]: {
      id: filter.id,
      filterState: { value: ['Paid Search'] },
      extraFormData: createExtraFormDataWithFilter('channel', ['Paid Search']),
    },
  };

  const { isDisabled, missingRequiredFilters } = getApplyState(
    dataMaskSelected,
    dataMaskApplied,
    [filter],
    [filter],
  );
  expect(missingRequiredFilters).toEqual([]);
  expect(isDisabled).toBe(false);
});

test('checkIsMissingRequiredValue counts NULL as a value for a select and as empty for a range', () => {
  const selectFilter = createFilter('filter-select', {
    enableEmptyFilter: true,
  });
  const rangeFilter = createFilter('filter-range', {
    enableEmptyFilter: true,
    filterType: 'filter_range',
  });

  expect(
    checkIsMissingRequiredValue(selectFilter, { value: [null] }),
  ).toBeFalsy();
  expect(
    checkIsMissingRequiredValue(rangeFilter, { value: [null, null] }),
  ).toBeTruthy();
  // An empty selection is empty whatever the filter is.
  expect(checkIsMissingRequiredValue(selectFilter, { value: [] })).toBeTruthy();
});

// getApplyState tests
test('getApplyState names a required filter out of scope when only out-of-scope filters changed', () => {
  // A descendant cleared by a parent change on another tab: nothing in scope
  // changed, so Apply is judged against every filter — and the name of the one
  // blocking it has to come from that same set.
  const inScope = createFilter('filter-in-scope', { name: 'State' });
  const outOfScope = createFilter('filter-out-of-scope', {
    enableEmptyFilter: true,
    name: 'City',
  });
  const dataMaskSelected: DataMaskStateWithId = {
    [inScope.id]: {
      id: inScope.id,
      filterState: { value: ['CA'] },
      extraFormData: createExtraFormDataWithFilter('state', ['CA']),
    },
    [outOfScope.id]: createDataMaskEntry(outOfScope.id, { value: null }),
  };
  const dataMaskApplied: DataMaskStateWithId = {
    [inScope.id]: {
      id: inScope.id,
      filterState: { value: ['CA'] },
      extraFormData: createExtraFormDataWithFilter('state', ['CA']),
    },
    [outOfScope.id]: {
      id: outOfScope.id,
      filterState: { value: ['Oakland'] },
      extraFormData: createExtraFormDataWithFilter('city', ['Oakland']),
    },
  };

  const { isDisabled, missingRequiredFilters } = getApplyState(
    dataMaskSelected,
    dataMaskApplied,
    [inScope],
    [inScope, outOfScope],
  );
  expect(isDisabled).toBe(true);
  expect(missingRequiredFilters.map(filter => filter.name)).toEqual(['City']);
  // Asked about the in-scope filters alone, the blocker is invisible — which
  // is why the two answers have to come from the same pass.
  expect(
    getMissingRequiredFilters(dataMaskSelected, dataMaskApplied, [inScope]),
  ).toEqual([]);
});

test('getApplyState names a required filter that is carrying a validation error', () => {
  // The error is drawn on the control, which may be folded away under "More
  // filters" — so Apply has to name it rather than assume it has been seen.
  const filter = createFilter('filter-1', {
    enableEmptyFilter: true,
    name: 'Channel',
  });
  const dataMaskSelected: DataMaskStateWithId = {
    [filter.id]: createDataMaskEntry(filter.id, {
      value: null,
      validateStatus: 'error',
    }),
  };
  const dataMaskApplied: DataMaskStateWithId = {
    [filter.id]: {
      id: filter.id,
      filterState: { value: ['Paid Search'] },
      extraFormData: createExtraFormDataWithFilter('channel', ['Paid Search']),
    },
  };

  const { isDisabled, missingRequiredFilters } = getApplyState(
    dataMaskSelected,
    dataMaskApplied,
    [filter],
    [filter],
  );
  expect(isDisabled).toBe(true);
  expect(missingRequiredFilters.map(f => f.name)).toEqual(['Channel']);
});

test('getApplyState names a required Range filter staged empty', () => {
  // A range filter spells its empty state [null, null], and that is what a
  // cascade stages into one. Reading the pair as a selection would leave Apply
  // disabled with nothing named to explain it.
  const filter = createFilter('filter-1', {
    enableEmptyFilter: true,
    name: 'Age',
    filterType: 'filter_range',
  });
  const dataMaskSelected: DataMaskStateWithId = {
    [filter.id]: createDataMaskEntry(filter.id, {
      value: [null, null],
      validateStatus: 'error',
    }),
  };
  const dataMaskApplied: DataMaskStateWithId = {
    [filter.id]: {
      id: filter.id,
      filterState: { value: [20, 60] },
      extraFormData: { filters: [{ col: 'age', op: '>=', val: 20 }] },
    },
  };

  const { isDisabled, missingRequiredFilters } = getApplyState(
    dataMaskSelected,
    dataMaskApplied,
    [filter],
    [filter],
  );
  expect(isDisabled).toBe(true);
  expect(missingRequiredFilters.map(f => f.name)).toEqual(['Age']);
});

test('getApplyState names no blockers when nothing changed', () => {
  // Apply is disabled because there is nothing to apply, which needs no
  // explanation of its own.
  const filter = createFilter('filter-1', {
    enableEmptyFilter: true,
    name: 'State',
  });
  const dataMask: DataMaskStateWithId = {
    [filter.id]: createDataMaskEntry(filter.id, { value: null }),
  };

  const { isDisabled, missingRequiredFilters } = getApplyState(
    dataMask,
    dataMask,
    [filter],
    [filter],
  );
  expect(isDisabled).toBe(true);
  expect(missingRequiredFilters).toEqual([]);
});

// checkIsApplyDisabled tests
test('checkIsApplyDisabled returns true when filters have validation errors', () => {
  const dataMaskSelected: DataMaskStateWithId = {
    'filter-1': createDataMaskEntry('filter-1', { validateStatus: 'error' }),
  };
  const dataMaskApplied: DataMaskStateWithId = {
    'filter-1': {
      id: 'filter-1',
      filterState: { value: ['CA'] },
      extraFormData: createExtraFormDataWithFilter('state', ['CA']),
    },
  };
  const filters = [createFilter('filter-1', { enableEmptyFilter: true })];

  expect(checkIsApplyDisabled(dataMaskSelected, dataMaskApplied, filters)).toBe(
    true,
  );
});

test('checkIsApplyDisabled returns false when selected and applied states differ', () => {
  const dataMaskSelected: DataMaskStateWithId = {
    'filter-1': {
      id: 'filter-1',
      filterState: { value: ['NY'] },
      extraFormData: createExtraFormDataWithFilter('state', ['NY']),
    },
  };
  const dataMaskApplied: DataMaskStateWithId = {
    'filter-1': {
      id: 'filter-1',
      filterState: { value: ['CA'] },
      extraFormData: createExtraFormDataWithFilter('state', ['CA']),
    },
  };
  const filters = [createFilter('filter-1', { enableEmptyFilter: false })];

  expect(checkIsApplyDisabled(dataMaskSelected, dataMaskApplied, filters)).toBe(
    false,
  );
});

test('checkIsApplyDisabled returns true when selected and applied states are identical', () => {
  const dataMaskSelected: DataMaskStateWithId = {
    'filter-1': {
      id: 'filter-1',
      filterState: { value: ['CA'] },
      extraFormData: createExtraFormDataWithFilter('state', ['CA']),
    },
  };
  const dataMaskApplied: DataMaskStateWithId = {
    'filter-1': {
      id: 'filter-1',
      filterState: { value: ['CA'] },
      extraFormData: createExtraFormDataWithFilter('state', ['CA']),
    },
  };
  const filters = [createFilter('filter-1', { enableEmptyFilter: false })];

  expect(checkIsApplyDisabled(dataMaskSelected, dataMaskApplied, filters)).toBe(
    true,
  );
});

test('checkIsApplyDisabled returns true when required filter is missing value in selected state', () => {
  const dataMaskSelected: DataMaskStateWithId = {
    'filter-1': createDataMaskEntry('filter-1', { value: undefined }),
  };
  const dataMaskApplied: DataMaskStateWithId = {
    'filter-1': {
      id: 'filter-1',
      filterState: { value: ['CA'] },
      extraFormData: createExtraFormDataWithFilter('state', ['CA']),
    },
  };
  const filters = [createFilter('filter-1', { enableEmptyFilter: true })];

  expect(checkIsApplyDisabled(dataMaskSelected, dataMaskApplied, filters)).toBe(
    true,
  );
});

test('checkIsApplyDisabled enables Apply after clearing a cascading defaultToFirstItem child', () => {
  // Regression: a child filter that is dependent on a parent and configured with
  // "Select first filter value by default" but NOT "Filter value is required"
  // must stay clearable — clearing it may not disable Apply.
  const parent = createFilter('parent', {
    enableEmptyFilter: true,
    controlValues: { defaultToFirstItem: true },
  });
  const child = createFilter('child', {
    enableEmptyFilter: false,
    controlValues: { defaultToFirstItem: true },
  });
  const dataMaskSelected: DataMaskStateWithId = {
    parent: {
      id: 'parent',
      filterState: { value: ['USA'] },
      extraFormData: createExtraFormDataWithFilter('country', ['USA']),
    },
    child: {
      id: 'child',
      filterState: { value: null },
      extraFormData: {},
    },
  };
  const dataMaskApplied: DataMaskStateWithId = {
    parent: {
      id: 'parent',
      filterState: { value: ['USA'] },
      extraFormData: createExtraFormDataWithFilter('country', ['USA']),
    },
    child: {
      id: 'child',
      filterState: { value: ['CA'] },
      extraFormData: createExtraFormDataWithFilter('state', ['CA']),
    },
  };

  expect(
    checkIsApplyDisabled(dataMaskSelected, dataMaskApplied, [parent, child]),
  ).toBe(false);
});

test('checkIsApplyDisabled enables Apply when Selected has a filter value not yet in Applied', () => {
  // Regression: when a required filter's default isn't applied (Applied missing
  // the entry) and the user types a value, Selected gains an entry Applied
  // doesn't have. Apply must be enabled so the user can commit the value.
  const dataMaskSelected: DataMaskStateWithId = {
    'filter-1': {
      id: 'filter-1',
      filterState: { value: ['CA'] },
      extraFormData: createExtraFormDataWithFilter('state', ['CA']),
    },
    'filter-2': {
      id: 'filter-2',
      filterState: { value: ['Product A'] },
      extraFormData: createExtraFormDataWithFilter('product', ['Product A']),
    },
  };
  const dataMaskApplied: DataMaskStateWithId = {
    'filter-1': {
      id: 'filter-1',
      filterState: { value: ['CA'] },
      extraFormData: createExtraFormDataWithFilter('state', ['CA']),
    },
  };
  const filters = [createFilter('filter-1'), createFilter('filter-2')];

  expect(checkIsApplyDisabled(dataMaskSelected, dataMaskApplied, filters)).toBe(
    false,
  );
});

test('checkIsApplyDisabled handles validation status recalculation scenario', () => {
  const dataMaskSelected: DataMaskStateWithId = {
    'filter-1': {
      id: 'filter-1',
      filterState: { validateStatus: undefined, value: ['CA'] },
      extraFormData: createExtraFormDataWithFilter('state', ['CA']),
    },
  };
  const dataMaskApplied: DataMaskStateWithId = {
    'filter-1': {
      id: 'filter-1',
      filterState: { value: undefined },
      extraFormData: {},
    },
  };
  const filters = [createFilter('filter-1', { enableEmptyFilter: true })];

  expect(checkIsApplyDisabled(dataMaskSelected, dataMaskApplied, filters)).toBe(
    false,
  );
});

test('checkIsApplyDisabled detects out-of-scope changes and enables Apply for explicit user changes', () => {
  const dataMaskSelected: DataMaskStateWithId = {
    'filter-in-scope': {
      id: 'filter-in-scope',
      filterState: { value: ['CA'] },
      extraFormData: createExtraFormDataWithFilter('state', ['CA']),
    },
    'filter-out-of-scope': {
      id: 'filter-out-of-scope',
      filterState: { value: ['New Product'] },
      extraFormData: createExtraFormDataWithFilter('product', ['New Product']),
    },
  };
  const dataMaskApplied: DataMaskStateWithId = {
    'filter-in-scope': {
      id: 'filter-in-scope',
      filterState: { value: ['CA'] },
      extraFormData: createExtraFormDataWithFilter('state', ['CA']),
    },
    'filter-out-of-scope': {
      id: 'filter-out-of-scope',
      filterState: { value: ['Product A'] },
      extraFormData: createExtraFormDataWithFilter('product', ['Product A']),
    },
  };
  const filtersInScope = [createFilter('filter-in-scope')];

  expect(
    checkIsApplyDisabled(dataMaskSelected, dataMaskApplied, filtersInScope),
  ).toBe(false);
});

test('checkIsApplyDisabled enables apply when in-scope filter has changes regardless of out-of-scope state', () => {
  const dataMaskSelected: DataMaskStateWithId = {
    'filter-in-scope': {
      id: 'filter-in-scope',
      filterState: { value: ['CA'] },
      extraFormData: createExtraFormDataWithFilter('state', ['CA']),
    },
    'filter-out-of-scope': {
      id: 'filter-out-of-scope',
      filterState: { value: undefined },
      extraFormData: {},
    },
  };
  const dataMaskApplied: DataMaskStateWithId = {
    'filter-in-scope': {
      id: 'filter-in-scope',
      filterState: { value: ['NY'] },
      extraFormData: createExtraFormDataWithFilter('state', ['NY']),
    },
    'filter-out-of-scope': {
      id: 'filter-out-of-scope',
      filterState: { value: ['Product A'] },
      extraFormData: createExtraFormDataWithFilter('product', ['Product A']),
    },
  };
  const filtersInScope = [createFilter('filter-in-scope')];

  expect(
    checkIsApplyDisabled(dataMaskSelected, dataMaskApplied, filtersInScope),
  ).toBe(false);
});

test('checkIsApplyDisabled only validates required filters that are in scope', () => {
  const dataMaskSelected: DataMaskStateWithId = {
    'filter-in-scope': {
      id: 'filter-in-scope',
      filterState: { value: ['CA'] },
      extraFormData: createExtraFormDataWithFilter('state', ['CA']),
    },
    'filter-out-of-scope-required': {
      id: 'filter-out-of-scope-required',
      filterState: { value: undefined },
      extraFormData: {},
    },
  };
  const dataMaskApplied: DataMaskStateWithId = {
    'filter-in-scope': {
      id: 'filter-in-scope',
      filterState: { value: ['NY'] },
      extraFormData: createExtraFormDataWithFilter('state', ['NY']),
    },
    'filter-out-of-scope-required': {
      id: 'filter-out-of-scope-required',
      filterState: { value: ['Product A'] },
      extraFormData: createExtraFormDataWithFilter('product', ['Product A']),
    },
  };
  const filtersInScope = [createFilter('filter-in-scope')];

  expect(
    checkIsApplyDisabled(dataMaskSelected, dataMaskApplied, filtersInScope),
  ).toBe(false);
});

test('CRITICAL: checkIsApplyDisabled Apply button must be ENABLED when out-of-scope filter has explicit changes', () => {
  const dataMaskSelected: DataMaskStateWithId = {
    'tab-a-filter': {
      id: 'tab-a-filter',
      filterState: { value: ['same-value'] },
      extraFormData: createExtraFormDataWithFilter('col_a', ['same-value']),
    },
    'tab-b-filter': {
      id: 'tab-b-filter',
      filterState: { value: ['new-value'] },
      extraFormData: createExtraFormDataWithFilter('col_b', ['new-value']),
    },
  };
  const dataMaskApplied: DataMaskStateWithId = {
    'tab-a-filter': {
      id: 'tab-a-filter',
      filterState: { value: ['same-value'] },
      extraFormData: createExtraFormDataWithFilter('col_a', ['same-value']),
    },
    'tab-b-filter': {
      id: 'tab-b-filter',
      filterState: { value: ['old-value'] },
      extraFormData: createExtraFormDataWithFilter('col_b', ['old-value']),
    },
  };
  const filtersInScope = [createFilter('tab-a-filter')];

  const result = checkIsApplyDisabled(
    dataMaskSelected,
    dataMaskApplied,
    filtersInScope,
  );
  expect(result).toBe(false);
});

test('CRITICAL: checkIsApplyDisabled Apply button must only consider in-scope required filter validation', () => {
  const dataMaskSelected: DataMaskStateWithId = {
    'tab-a-required': {
      id: 'tab-a-required',
      filterState: { value: ['has-value'] },
      extraFormData: createExtraFormDataWithFilter('col_a', ['has-value']),
    },
    'tab-b-required': {
      id: 'tab-b-required',
      filterState: { value: undefined },
      extraFormData: {},
    },
  };
  const dataMaskApplied: DataMaskStateWithId = {
    'tab-a-required': {
      id: 'tab-a-required',
      filterState: { value: ['old-value'] },
      extraFormData: createExtraFormDataWithFilter('col_a', ['old-value']),
    },
    'tab-b-required': {
      id: 'tab-b-required',
      filterState: { value: ['had-value'] },
      extraFormData: createExtraFormDataWithFilter('col_b', ['had-value']),
    },
  };
  const filtersInScope = [
    createFilter('tab-a-required', { enableEmptyFilter: true }),
  ];

  const result = checkIsApplyDisabled(
    dataMaskSelected,
    dataMaskApplied,
    filtersInScope,
  );
  expect(result).toBe(false);
});

test('checkIsApplyDisabled disables Apply when in-scope required filter is empty', () => {
  const dataMaskSelected: DataMaskStateWithId = {
    'required-filter': {
      id: 'required-filter',
      filterState: { value: undefined },
      extraFormData: {},
    },
  };
  const dataMaskApplied: DataMaskStateWithId = {
    'required-filter': {
      id: 'required-filter',
      filterState: { value: ['had-value'] },
      extraFormData: createExtraFormDataWithFilter('col', ['had-value']),
    },
  };
  const filtersInScope = [
    createFilter('required-filter', { enableEmptyFilter: true }),
  ];

  const result = checkIsApplyDisabled(
    dataMaskSelected,
    dataMaskApplied,
    filtersInScope,
  );
  expect(result).toBe(true);
});

test('checkIsApplyDisabled enabled when in-scope filter has changes, even if out-of-scope required is empty', () => {
  const dataMaskSelected: DataMaskStateWithId = {
    'tab-a-filter': {
      id: 'tab-a-filter',
      filterState: { value: ['new-value'] },
      extraFormData: createExtraFormDataWithFilter('col_a', ['new-value']),
    },
    'tab-b-required': {
      id: 'tab-b-required',
      filterState: { value: undefined },
      extraFormData: {},
    },
  };
  const dataMaskApplied: DataMaskStateWithId = {
    'tab-a-filter': {
      id: 'tab-a-filter',
      filterState: { value: ['old-value'] },
      extraFormData: createExtraFormDataWithFilter('col_a', ['old-value']),
    },
    'tab-b-required': {
      id: 'tab-b-required',
      filterState: { value: ['was-set'] },
      extraFormData: createExtraFormDataWithFilter('col_b', ['was-set']),
    },
  };
  const filtersInScope = [createFilter('tab-a-filter')];
  const allFilters = [
    createFilter('tab-a-filter'),
    createFilter('tab-b-required', { enableEmptyFilter: true }),
  ];

  const result = checkIsApplyDisabled(
    dataMaskSelected,
    dataMaskApplied,
    filtersInScope,
    allFilters,
  );
  expect(result).toBe(false);
});

test('checkIsApplyDisabled disabled when ONLY out-of-scope changes exist and required filter is empty', () => {
  const dataMaskSelected: DataMaskStateWithId = {
    'tab-a-filter': {
      id: 'tab-a-filter',
      filterState: { value: ['same-value'] },
      extraFormData: createExtraFormDataWithFilter('col_a', ['same-value']),
    },
    'tab-b-required': {
      id: 'tab-b-required',
      filterState: { value: undefined },
      extraFormData: {},
    },
  };
  const dataMaskApplied: DataMaskStateWithId = {
    'tab-a-filter': {
      id: 'tab-a-filter',
      filterState: { value: ['same-value'] },
      extraFormData: createExtraFormDataWithFilter('col_a', ['same-value']),
    },
    'tab-b-required': {
      id: 'tab-b-required',
      filterState: { value: ['was-set'] },
      extraFormData: createExtraFormDataWithFilter('col_b', ['was-set']),
    },
  };
  const filtersInScope = [createFilter('tab-a-filter')];
  const allFilters = [
    createFilter('tab-a-filter'),
    createFilter('tab-b-required', { enableEmptyFilter: true }),
  ];

  const result = checkIsApplyDisabled(
    dataMaskSelected,
    dataMaskApplied,
    filtersInScope,
    allFilters,
  );
  expect(result).toBe(true);
});

test('checkIsApplyDisabled enabled when user sets value for out-of-scope required filter', () => {
  const dataMaskSelected: DataMaskStateWithId = {
    'tab-a-filter': {
      id: 'tab-a-filter',
      filterState: { value: ['value'] },
      extraFormData: createExtraFormDataWithFilter('col_a', ['value']),
    },
    'tab-b-required': {
      id: 'tab-b-required',
      filterState: { value: ['user-selected'] },
      extraFormData: createExtraFormDataWithFilter('col_b', ['user-selected']),
    },
  };
  const dataMaskApplied: DataMaskStateWithId = {
    'tab-a-filter': {
      id: 'tab-a-filter',
      filterState: { value: ['value'] },
      extraFormData: createExtraFormDataWithFilter('col_a', ['value']),
    },
    'tab-b-required': {
      id: 'tab-b-required',
      filterState: { value: ['old-value'] },
      extraFormData: createExtraFormDataWithFilter('col_b', ['old-value']),
    },
  };
  const filtersInScope = [createFilter('tab-a-filter')];
  const allFilters = [
    createFilter('tab-a-filter'),
    createFilter('tab-b-required', { enableEmptyFilter: true }),
  ];

  const result = checkIsApplyDisabled(
    dataMaskSelected,
    dataMaskApplied,
    filtersInScope,
    allFilters,
  );
  expect(result).toBe(false);
});

// getFiltersToApply tests
test('CRITICAL: getFiltersToApply includes in-scope filters regardless of value', () => {
  const dataMaskSelected: DataMaskStateWithId = {
    'in-scope-with-value': {
      id: 'in-scope-with-value',
      filterState: { value: ['CA'] },
      extraFormData: {},
    },
    'in-scope-empty': {
      id: 'in-scope-empty',
      filterState: { value: undefined },
      extraFormData: {},
    },
  };
  const inScopeFilterIds = new Set(['in-scope-with-value', 'in-scope-empty']);

  const result = getFiltersToApply(dataMaskSelected, inScopeFilterIds);

  expect(result).toContain('in-scope-with-value');
  expect(result).toContain('in-scope-empty');
});

test('getFiltersToApply includes forced out-of-scope filters even without a value', () => {
  const dataMaskSelected: DataMaskStateWithId = {
    'cascade-cleared': {
      id: 'cascade-cleared',
      filterState: { value: null },
      extraFormData: {},
    },
    'untouched-empty': {
      id: 'untouched-empty',
      filterState: { value: undefined },
      extraFormData: {},
    },
  };

  const result = getFiltersToApply(
    dataMaskSelected,
    new Set(),
    new Set(['cascade-cleared']),
  );

  expect(result).toEqual(['cascade-cleared']);
});

test('CRITICAL: getFiltersToApply includes out-of-scope filters ONLY if they have a value', () => {
  const dataMaskSelected: DataMaskStateWithId = {
    'in-scope': {
      id: 'in-scope',
      filterState: { value: ['CA'] },
      extraFormData: {},
    },
    'out-of-scope-with-value': {
      id: 'out-of-scope-with-value',
      filterState: { value: ['Product'] },
      extraFormData: {},
    },
    'out-of-scope-empty': {
      id: 'out-of-scope-empty',
      filterState: { value: undefined },
      extraFormData: {},
    },
    'out-of-scope-null': {
      id: 'out-of-scope-null',
      filterState: { value: null },
      extraFormData: {},
    },
  };
  const inScopeFilterIds = new Set(['in-scope']);

  const result = getFiltersToApply(dataMaskSelected, inScopeFilterIds);

  expect(result).toContain('in-scope');
  expect(result).toContain('out-of-scope-with-value');
  expect(result).not.toContain('out-of-scope-empty');
  expect(result).not.toContain('out-of-scope-null');
});

test('CRITICAL: getFiltersToApply scenario - Clear All on Tab B, then apply on Tab A', () => {
  const dataMaskSelected: DataMaskStateWithId = {
    'tab-a-filter': {
      id: 'tab-a-filter',
      filterState: { value: ['selected-value'] },
      extraFormData: {},
    },
    'tab-b-required': {
      id: 'tab-b-required',
      filterState: { value: undefined },
      extraFormData: {},
    },
  };
  const inScopeFilterIds = new Set(['tab-a-filter']);

  const result = getFiltersToApply(dataMaskSelected, inScopeFilterIds);

  expect(result).toContain('tab-a-filter');
  expect(result).not.toContain('tab-b-required');
});

test('CRITICAL: getFiltersToApply scenario - Change out-of-scope filter via "Filters out of scope" panel', () => {
  const dataMaskSelected: DataMaskStateWithId = {
    'tab-a-filter': {
      id: 'tab-a-filter',
      filterState: { value: ['value-a'] },
      extraFormData: {},
    },
    'tab-b-filter': {
      id: 'tab-b-filter',
      filterState: { value: ['value-b'] },
      extraFormData: {},
    },
  };
  const inScopeFilterIds = new Set(['tab-a-filter']);

  const result = getFiltersToApply(dataMaskSelected, inScopeFilterIds);

  expect(result).toContain('tab-a-filter');
  expect(result).toContain('tab-b-filter');
});

test('getFiltersToApply handles empty dataMaskSelected', () => {
  const dataMaskSelected: DataMaskStateWithId = {};
  const inScopeFilterIds = new Set(['filter-1']);

  const result = getFiltersToApply(dataMaskSelected, inScopeFilterIds);

  expect(result).toEqual([]);
});

test('getFiltersToApply handles null dataMask entries', () => {
  const dataMaskSelected = {
    'filter-1': null,
    'filter-2': {
      id: 'filter-2',
      filterState: { value: ['CA'] },
      extraFormData: {},
    },
  } as unknown as DataMaskStateWithId;
  const inScopeFilterIds = new Set(['filter-1', 'filter-2']);

  const result = getFiltersToApply(dataMaskSelected, inScopeFilterIds);

  expect(result).not.toContain('filter-1');
  expect(result).toContain('filter-2');
});

test('getAppliedFilterLogPayload records id, name, and whether a value is set', () => {
  const dataMaskSelected = {
    'filter-1': createDataMaskEntry('filter-1', { value: 'name@example.com' }),
    'filter-2': createDataMaskEntry('filter-2', { value: null }),
    'customization-1': createDataMaskEntry('customization-1', {
      value: 'hidden',
    }),
  } as DataMaskStateWithId;

  const result = getAppliedFilterLogPayload(
    ['filter-1', 'filter-2', 'customization-1'],
    {
      'filter-1': { name: 'Customer' },
      'filter-2': { name: 'Status' },
    },
    dataMaskSelected,
  );

  expect(result).toEqual([
    { id: 'filter-1', name: 'Customer', hasValue: true },
    { id: 'filter-2', name: 'Status', hasValue: false },
  ]);
  expect(JSON.stringify(result)).not.toContain('name@example.com');
  expect(JSON.stringify(result)).not.toContain('hidden');
});

test('clearedCustomizationTarget preserves the datasourceType of a semantic view through a clear', () => {
  const cleared = clearedCustomizationTarget({
    datasetId: 306,
    datasourceType: DatasourceType.SemanticView,
    column: { name: 'Orders Status' },
  });

  // The selected column is dropped, but the binding (id + type) survives —
  // dropping datasourceType would rebind the view to the colliding regular
  // dataset on the next resolution.
  expect(cleared).toEqual({
    datasetId: 306,
    datasourceType: DatasourceType.SemanticView,
  });
});

test('clearedCustomizationTarget omits datasourceType for a regular dataset target', () => {
  const cleared = clearedCustomizationTarget({
    datasetId: 306,
    column: { name: 'city' },
  });

  // No type key is emitted (not `datasourceType: undefined`), matching a
  // regular dataset and the legacy shape.
  expect(cleared).toEqual({ datasetId: 306 });
  expect('datasourceType' in cleared).toBe(false);
});

test('clearedCustomizationTarget tolerates an absent target', () => {
  // toStrictEqual (not toEqual) so the `datasetId` key must actually be present,
  // rather than the assertion passing against a bare {}.
  expect(clearedCustomizationTarget(undefined)).toStrictEqual({
    datasetId: undefined,
  });
});

test('cross-filter verbose maps use each chart own labels on a shared datasource', () => {
  const datasource = {
    verbose_map: { shared_column: 'Dataset label' },
    chart_display_labels: {
      '12': { country_name: 'Country', shared_column: 'Chart label' },
      '13': { sum__num: 'Population' },
    },
  };
  const { result } = renderHook(() => useChartsVerboseMaps(), {
    wrapper: createWrapper({
      useRedux: true,
      initialState: {
        datasources: { '7__table': datasource },
        sliceEntities: {
          slices: {
            12: { form_data: { datasource: '7__table' } },
            13: { form_data: { datasource: '7__table' } },
            14: { form_data: { datasource: 'missing__table' } },
          },
        },
      },
    }),
  });

  expect(result.current).toEqual({
    '12': { country_name: 'Country', shared_column: 'Dataset label' },
    '13': { sum__num: 'Population', shared_column: 'Dataset label' },
    '14': {},
  });
  expect(datasource.verbose_map).toEqual({ shared_column: 'Dataset label' });
});

test('isRequiredFirst is true only for requiredFirst === true', () => {
  expect(isRequiredFirst({ requiredFirst: true })).toBe(true);
  expect(isRequiredFirst({ requiredFirst: {} as unknown as boolean })).toBe(
    false,
  );
  expect(isRequiredFirst({ requiredFirst: false })).toBe(false);
  expect(isRequiredFirst({})).toBe(false);
});

const UNSET = { max_span: null, max_look_back: null, max_look_forward: null };
const SPAN_90 = { ...UNSET, max_span: { quantity: 90, time_grain: 'P1D' } };
const STRICT_DATASET = {
  ...UNSET,
  max_look_back: { quantity: 1, time_grain: 'P1Y' },
};
const FILTER_RANGE: ChartRange = {
  since: '2025-10-30T00:00:00',
  until: '2026-10-30T00:00:00',
  time_offset: null,
  source: [{ kind: 'time_range', query_index: 0, index: null }],
};
const SPAN_FAILURE = {
  reason: 'MAX_SPAN_EXCEEDED' as const,
  rule: 'max_span' as const,
  field: 'range' as const,
  limit: {
    source: 'dashboard' as const,
    quantity: 90,
    time_grain: 'P1D',
    sub_day: false,
    text: '90 days',
  },
  message: "Range can't be longer than 90 days. This one is 365 days.",
  range: FILTER_RANGE,
};

const limitsState = (overrides: Record<string, unknown> = {}) =>
  ({
    charts: {
      1: { form_data: { datasource: '7__table' } },
      2: { form_data: { datasource: '8__table' } },
    },
    dataMask: {
      'NATIVE_FILTER-1': {
        id: 'NATIVE_FILTER-1',
        filterState: { value: 'Last year' },
        extraFormData: { time_range: 'Last year' },
      },
    },
    timeRangeLimits: {
      status: 'loaded',
      dashboardId: 9,
      request: 1,
      payload: {
        global: UNSET,
        dashboard: SPAN_90,
        datasets: [
          { id: 7, name: 'calls', policy: STRICT_DATASET },
          { id: 8, name: 'queues', policy: STRICT_DATASET },
        ],
        timezone: 'UTC',
      },
      charts: {
        1: {
          signature: '{}',
          status: 'invalid',
          failures: [SPAN_FAILURE],
          attribution: {
            filterId: 'NATIVE_FILTER-1',
            filterValue: 'Last year',
            chart: false,
          },
        },
      },
    },
    ...overrides,
  }) as unknown as RootState;

beforeEach(() => {
  window.featureFlags = { TIME_RANGE_LIMITS: true };
});
afterEach(() => {
  window.featureFlags = {};
});

test('stripLimitFlags removes the time range limit keys and keeps the rest', () => {
  expect(
    stripLimitFlags({
      extraFormData: { time_range: 'Last year' },
      filterState: {
        value: 'Last year',
        validateStatus: 'error',
        limitInvalid: true,
        validateMessage: 'Longer than 90 days',
      },
    }),
  ).toEqual({
    extraFormData: { time_range: 'Last year' },
    filterState: { value: 'Last year' },
  });
});

test('stripLimitFlags leaves a plain data mask as it is', () => {
  const dataMask = {
    filterState: { value: ['a'], validateStatus: 'error' as const },
    extraFormData: {},
  };
  expect(stripLimitFlags(dataMask)).toBe(dataMask);
});

test('limitFailureMessage: "Longer than" text for the span, the picker text otherwise', () => {
  expect(limitFailureMessage(SPAN_FAILURE)).toBe('Longer than 90 days');
  expect(
    limitFailureMessage({
      ...SPAN_FAILURE,
      reason: 'MAX_LOOK_BACK_EXCEEDED',
      rule: 'max_look_back',
      field: 'start',
      message: "Start can't be earlier than Oct 30, 2025 (1 year ago).",
    }),
  ).toBe("Start can't be earlier than Oct 30, 2025 (1 year ago).");
});

test('the filter picker gets the global limits, the datasets of its charts and the dashboard limits', () => {
  expect(selectFilterTimeRangeLimits(limitsState(), [1])).toEqual({
    levels: [
      { source: 'global', policy: UNSET },
      { source: 'dataset', policy: STRICT_DATASET },
      { source: 'dashboard', policy: SPAN_90 },
    ],
    dashboardId: 9,
    timezone: 'UTC',
  });
});

test('the filter picker skips the dataset policy of a chart that is not on that dataset table', () => {
  const state = limitsState({
    charts: {
      1: { form_data: { datasource: '7__query' } },
      2: { form_data: { datasource: '8__semantic_view' } },
    },
  });
  expect(selectFilterTimeRangeLimits(state, [1, 2, 3])?.levels).toEqual([
    { source: 'global', policy: UNSET },
    { source: 'dashboard', policy: SPAN_90 },
  ]);
});

test('a reload of the same limits keeps the last loaded ones for the filter picker', () => {
  expect(
    selectFilterTimeRangeLimits(
      limitsState({
        timeRangeLimits: {
          ...limitsState().timeRangeLimits,
          status: 'loading',
          request: 2,
        },
      }),
      [1],
    ),
  ).toEqual(selectFilterTimeRangeLimits(limitsState(), [1]));
});

test('the filter picker gets no limits on the first load, after a failed load, or with the flag off', () => {
  expect(
    selectFilterTimeRangeLimits(
      limitsState({
        timeRangeLimits: {
          ...limitsState().timeRangeLimits,
          status: 'loading',
          payload: null,
        },
      }),
      [1],
    ),
  ).toBeUndefined();
  expect(
    selectFilterTimeRangeLimits(
      limitsState({
        timeRangeLimits: {
          ...limitsState().timeRangeLimits,
          status: 'failed',
          payload: null,
        },
      }),
      [1],
    ),
  ).toBeUndefined();
  window.featureFlags = {};
  expect(selectFilterTimeRangeLimits(limitsState(), [1])).toBe(undefined);
});

test('a held chart marks the filter its failing range came from, for the applied value', () => {
  expect(selectServerMarks(limitsState())).toEqual({
    'NATIVE_FILTER-1': { value: 'Last year', failure: SPAN_FAILURE },
  });
});

test('no mark once the applied value differs from the one the chart was checked with', () => {
  const state = limitsState({
    dataMask: {
      'NATIVE_FILTER-1': {
        id: 'NATIVE_FILTER-1',
        filterState: { value: 'Last week' },
        extraFormData: { time_range: 'Last week' },
      },
    },
  });
  expect(selectServerMarks(state)).toEqual({});
});

test('a range from the chart itself marks no filter', () => {
  const base = limitsState();
  const state = limitsState({
    timeRangeLimits: {
      ...base.timeRangeLimits,
      charts: {
        1: {
          ...base.timeRangeLimits.charts[1],
          attribution: { filterId: null, filterValue: null, chart: true },
        },
      },
    },
  });
  expect(selectServerMarks(state)).toEqual({});
});

test('a time filter has the time zone that all its charts share', () => {
  const chart = (datasource: string) => ({ form_data: { datasource } });
  const state = {
    charts: {
      1: chart('1__table'),
      2: chart('2__table'),
      3: chart('3__table'),
      4: chart('4__table'),
    },
    datasources: {
      '1__table': { effective_timezone: 'Asia/Tokyo' },
      '2__table': { effective_timezone: 'Asia/Tokyo' },
      '3__table': { effective_timezone: 'UTC' },
      '4__table': { effective_timezone: null },
    },
  } as unknown as RootState;
  expect(selectFilterTimezone(state, [1, 2])).toBe('Asia/Tokyo');
  expect(selectFilterTimezone(state, [1, 3])).toBeNull();
  expect(selectFilterTimezone(state, [1, 4])).toBeNull();
  expect(selectFilterTimezone(state, [])).toBeNull();
  expect(selectFilterTimezone(state, undefined)).toBeNull();
});
