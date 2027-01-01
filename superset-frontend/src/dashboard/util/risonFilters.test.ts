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
  FilterConfiguration,
  PartialFilters,
} from '@superset-ui/core';
import { HYDRATE_DASHBOARD } from 'src/dashboard/actions/hydrate';
import dataMaskReducer from 'src/dataMask/reducer';
import { SelectFilterOperatorType } from 'src/filters/components/Select/types';
import {
  injectRisonFiltersIntelligently,
  RisonFilter,
  parseRisonFilters,
  risonFiltersToExtraFormDataFilters,
  risonFiltersToString,
  risonToAdhocFilters,
  updateUrlWithUnmatchedFilters,
} from './risonFilters';

// The deployment root is read through `getBootstrapData`; intercepting it
// here is how a subdirectory deployment is simulated.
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

afterEach(() => {
  mockApplicationRoot.mockReturnValue('');
});

const mockNativeFilters: PartialFilters = {
  filter_1: {
    id: 'filter_1',
    targets: [
      {
        column: { name: 'country' },
        datasetId: 1,
      },
    ],
    filterType: 'filter_select',
  },
  filter_2: {
    id: 'filter_2',
    targets: [
      {
        column: { name: 'year' },
        datasetId: 1,
      },
    ],
    filterType: 'filter_range',
  },
  filter_3: {
    id: 'filter_3',
    targets: [
      {
        column: { name: 'Country Code' },
        datasetId: 1,
      },
    ],
    filterType: 'filter_select',
  },
};

const mockDataMask: DataMaskStateWithId = {
  filter_1: {
    id: 'filter_1',
    filterState: { value: undefined },
    ownState: {},
  },
};

test('should parse simple Rison filters', () => {
  const risonString = '(country:USA,year:2024)';
  const result = parseRisonFilters(risonString);

  expect(result).toHaveLength(2);
  expect(result[0]).toEqual({
    subject: 'country',
    operator: '==',
    comparator: 'USA',
  });
  expect(result[1]).toEqual({
    subject: 'year',
    operator: '==',
    comparator: 2024,
  });
});

test('should parse IN operator with array syntax', () => {
  const result = parseRisonFilters('(country:!(USA,Canada))');

  expect(result).toHaveLength(1);
  expect(result[0]).toEqual({
    subject: 'country',
    operator: 'IN',
    comparator: ['USA', 'Canada'],
  });
});

test('should parse BETWEEN operator', () => {
  const result = parseRisonFilters('(msrp:(between:!(35,200)))');

  expect(result).toHaveLength(1);
  expect(result[0]).toEqual({
    subject: 'msrp',
    operator: 'BETWEEN',
    comparator: [35, 200],
  });
});

test('should parse NOT operator', () => {
  const result = parseRisonFilters('(NOT:(country:USA))');

  expect(result).toHaveLength(1);
  expect(result[0].operator).toBe('!=');
  expect(result[0].comparator).toBe('USA');
});

test('NOT negates comparison and LIKE operators', () => {
  expect(parseRisonFilters('(NOT:(sales:(gt:100)))')).toEqual([
    { subject: 'sales', operator: '<=', comparator: 100 },
  ]);
  expect(parseRisonFilters('(NOT:(sales:(gte:100)))')[0].operator).toBe('<');
  expect(parseRisonFilters('(NOT:(sales:(lt:100)))')[0].operator).toBe('>=');
  expect(parseRisonFilters('(NOT:(sales:(lte:100)))')[0].operator).toBe('>');
  expect(parseRisonFilters("(NOT:(name:(like:'%smith%')))")).toEqual([
    { subject: 'name', operator: 'NOT LIKE', comparator: '%smith%' },
  ]);
  expect(parseRisonFilters('(NOT:(country:!(USA,Canada)))')).toEqual([
    { subject: 'country', operator: 'NOT IN', comparator: ['USA', 'Canada'] },
  ]);
});

test('NOT drops a BETWEEN it cannot negate', () => {
  expect(
    parseRisonFilters('(NOT:(msrp:(between:!(35,200))),country:USA)'),
  ).toEqual([{ subject: 'country', operator: '==', comparator: 'USA' }]);
});

test('OR on one column becomes a single IN', () => {
  expect(
    parseRisonFilters('(OR:!((country:USA),(country:!(Canada,USA))))'),
  ).toEqual([
    { subject: 'country', operator: 'IN', comparator: ['USA', 'Canada'] },
  ]);
});

test('OR keeps the filters next to it', () => {
  expect(
    parseRisonFilters('(OR:!((country:USA),(country:Canada)),year:2024)'),
  ).toEqual([
    { subject: 'country', operator: 'IN', comparator: ['USA', 'Canada'] },
    { subject: 'year', operator: '==', comparator: 2024 },
  ]);
});

test('OR that is not one IN is dropped instead of AND-ed', () => {
  expect(
    parseRisonFilters('(OR:!((country:USA),(region:EMEA)),year:2024)'),
  ).toEqual([{ subject: 'year', operator: '==', comparator: 2024 }]);
  expect(
    parseRisonFilters("(OR:!((country:USA),(country:(like:'C%'))),year:2024)"),
  ).toEqual([{ subject: 'year', operator: '==', comparator: 2024 }]);
  expect(
    parseRisonFilters('(OR:!((country:USA,year:2024)),year:2024)'),
  ).toEqual([{ subject: 'year', operator: '==', comparator: 2024 }]);
  expect(
    parseRisonFilters(
      '(OR:!((OR:!((country:USA))),(OR:!((country:Canada)))),year:2024)',
    ),
  ).toEqual([{ subject: 'year', operator: '==', comparator: 2024 }]);
  expect(parseRisonFilters('(OR:!(a,a),year:2024)')).toEqual([
    { subject: 'year', operator: '==', comparator: 2024 },
  ]);
  expect(parseRisonFilters('(OR:!(),year:2024)')).toEqual([
    { subject: 'year', operator: '==', comparator: 2024 },
  ]);
});

test('NOT and OR drop an operator they do not know', () => {
  expect(parseRisonFilters('(NOT:(name:(ilike:x)),year:2024)')).toEqual([
    { subject: 'year', operator: '==', comparator: 2024 },
  ]);
  expect(
    parseRisonFilters('(OR:!((name:(ilike:x)),(name:y)),year:2024)'),
  ).toEqual([{ subject: 'year', operator: '==', comparator: 2024 }]);
  expect(
    parseRisonFilters('(OR:!((name:!((ilike:x))),(name:y)),year:2024)'),
  ).toEqual([{ subject: 'year', operator: '==', comparator: 2024 }]);
  expect(parseRisonFilters('(OR:!((name:!n),(name:y)))')).toEqual([
    { subject: 'name', operator: 'IN', comparator: [null, 'y'] },
  ]);
});

test('NOT drops a nested OR or NOT', () => {
  expect(
    parseRisonFilters(
      '(NOT:(OR:!((country:USA)),NOT:(country:USA)),year:2024)',
    ),
  ).toEqual([{ subject: 'year', operator: '==', comparator: 2024 }]);
});

test('negated filters read back the same after encoding', () => {
  const filters: RisonFilter[] = [
    { subject: 'sales', operator: '<=', comparator: 100 },
    { subject: 'name', operator: 'NOT LIKE', comparator: '%smith%' },
    { subject: 'country', operator: 'NOT IN', comparator: ['USA'] },
    { subject: 'region', operator: '!=', comparator: 'EMEA' },
  ];
  expect(parseRisonFilters(risonFiltersToString(filters))).toEqual(
    expect.arrayContaining(filters),
  );
  expect(parseRisonFilters(risonFiltersToString(filters))).toHaveLength(4);
});

test('drops a top-level operator it does not know', () => {
  expect(parseRisonFilters("(name:(ilike:'acme'),year:2024)")).toEqual([
    { subject: 'year', operator: '==', comparator: 2024 },
  ]);
  expect(parseRisonFilters('(name:!((ilike:x)))')).toEqual([]);
});

test('drops an empty list, which the backend rejects', () => {
  expect(parseRisonFilters('(country:!(),NOT:(region:!()),year:2024)')).toEqual(
    [{ subject: 'year', operator: '==', comparator: 2024 }],
  );
});

test('an operator object with two keys applies both conditions', () => {
  expect(parseRisonFilters('(year:(gte:2020,lte:2024))')).toEqual([
    { subject: 'year', operator: '>=', comparator: 2020 },
    { subject: 'year', operator: '<=', comparator: 2024 },
  ]);
});

test('an operator object with two keys reads back after encoding', () => {
  const filters = parseRisonFilters('(year:(gte:2020,lte:2024),country:USA)');
  const readBack = parseRisonFilters(risonFiltersToString(filters));
  expect(readBack).toHaveLength(filters.length);
  expect(readBack).toEqual(expect.arrayContaining(filters));
});

test('an operator object with a key it does not know is dropped whole', () => {
  const warn = jest.spyOn(console, 'warn').mockImplementation(() => {});
  try {
    expect(parseRisonFilters('(year:(gte:2020,ilike:x),country:USA)')).toEqual([
      { subject: 'country', operator: '==', comparator: 'USA' },
    ]);
    expect(warn).toHaveBeenCalledWith(
      'Ignoring unsupported Rison condition:',
      'year',
    );
  } finally {
    warn.mockRestore();
  }
});

test('NOT drops an operator object with two keys it cannot negate', () => {
  const warn = jest.spyOn(console, 'warn').mockImplementation(() => {});
  try {
    expect(
      parseRisonFilters('(NOT:(year:(gte:2020,lte:2024)),country:USA)'),
    ).toEqual([{ subject: 'country', operator: '==', comparator: 'USA' }]);
    expect(warn).toHaveBeenCalledWith(
      'Ignoring unsupported Rison NOT condition:',
      'year',
    );
  } finally {
    warn.mockRestore();
  }
});

test('OR drops a branch with an operator object of two keys', () => {
  expect(
    parseRisonFilters('(OR:!((year:(gte:2020,lte:2024)),(year:2025)),x:1)'),
  ).toEqual([{ subject: 'x', operator: '==', comparator: 1 }]);
});

test('an empty operator object is skipped and the other filters still apply', () => {
  const warn = jest.spyOn(console, 'warn').mockImplementation(() => {});
  try {
    expect(parseRisonFilters('(name:(),year:2024)')).toEqual([
      { subject: 'year', operator: '==', comparator: 2024 },
    ]);
    expect(warn).toHaveBeenCalledWith(
      'Ignoring unsupported Rison condition:',
      'name',
    );
    expect(parseRisonFilters('(NOT:(name:()),year:2024)')).toEqual([
      { subject: 'year', operator: '==', comparator: 2024 },
    ]);
    expect(parseRisonFilters('(OR:!((name:()),(name:x)),year:2024)')).toEqual([
      { subject: 'year', operator: '==', comparator: 2024 },
    ]);
  } finally {
    warn.mockRestore();
  }
});

test.each(['(between:5)', '(between:!(5))', '(between:!(1,2,3))'])(
  'a between that is not a two-value list is skipped: %s',
  operatorObject => {
    const warn = jest.spyOn(console, 'warn').mockImplementation(() => {});
    try {
      expect(parseRisonFilters(`(x:${operatorObject},year:2024)`)).toEqual([
        { subject: 'year', operator: '==', comparator: 2024 },
      ]);
      expect(warn).toHaveBeenCalledWith(
        'Ignoring unsupported Rison condition:',
        'x',
      );
    } finally {
      warn.mockRestore();
    }
  },
);

test('should parse comparison operators', () => {
  expect(parseRisonFilters('(sales:(gt:100000))')[0].operator).toBe('>');
  expect(parseRisonFilters('(age:(gte:18))')[0].operator).toBe('>=');
  expect(parseRisonFilters('(temp:(lt:32))')[0].operator).toBe('<');
  expect(parseRisonFilters('(price:(lte:1000))')[0].operator).toBe('<=');
});

test('should return empty array for invalid Rison', () => {
  expect(parseRisonFilters('invalid rison')).toEqual([]);
  expect(parseRisonFilters('(unclosed')).toEqual([]);
});

test('should match Rison filter to native filter by column name', () => {
  const risonFilters: RisonFilter[] = [
    { subject: 'country', operator: '==', comparator: 'USA' },
  ];

  const result = injectRisonFiltersIntelligently(
    risonFilters,
    mockNativeFilters,
    mockDataMask,
  );

  expect(result.updatedDataMask.filter_1.filterState?.value).toEqual(['USA']);
  expect(result.unmatchedFilters).toHaveLength(0);
});

test('should match column names with spaces (case-insensitive)', () => {
  const risonFilters: RisonFilter[] = [
    { subject: 'Country Code', operator: '==', comparator: 'USA' },
  ];

  const result = injectRisonFiltersIntelligently(
    risonFilters,
    mockNativeFilters,
    mockDataMask,
  );

  expect(result.updatedDataMask.filter_3.filterState?.value).toEqual(['USA']);
  expect(result.unmatchedFilters).toHaveLength(0);
});

test('should match column names case-insensitively', () => {
  const risonFilters: RisonFilter[] = [
    { subject: 'country code', operator: '==', comparator: 'USA' },
  ];

  const result = injectRisonFiltersIntelligently(
    risonFilters,
    mockNativeFilters,
    mockDataMask,
  );

  expect(result.updatedDataMask.filter_3.filterState?.value).toEqual(['USA']);
  expect(result.unmatchedFilters).toHaveLength(0);
});

test('should handle unmatched filters with fallback', () => {
  const risonFilters: RisonFilter[] = [
    { subject: 'region', operator: '==', comparator: 'North America' },
  ];

  const result = injectRisonFiltersIntelligently(
    risonFilters,
    mockNativeFilters,
    mockDataMask,
  );

  expect(result.unmatchedFilters).toHaveLength(1);
  expect(result.unmatchedFilters[0].subject).toBe('region');
});

test('should convert values correctly for different filter types', () => {
  const risonFilters: RisonFilter[] = [
    { subject: 'country', operator: '==', comparator: 'USA' },
    { subject: 'year', operator: 'BETWEEN', comparator: [2020, 2024] },
  ];

  const result = injectRisonFiltersIntelligently(
    risonFilters,
    mockNativeFilters,
    mockDataMask,
  );

  // Select filter should be array
  expect(result.updatedDataMask.filter_1.filterState?.value).toEqual(['USA']);

  // Range filter should be a [min, max] tuple, as RangeFilterPlugin expects
  expect(result.updatedDataMask.filter_2.filterState?.value).toEqual([
    2020, 2024,
  ]);

  expect(result.unmatchedFilters).toHaveLength(0);
});

test('should set extraFormData for auto-application on select filters', () => {
  const risonFilters: RisonFilter[] = [
    { subject: 'country', operator: '==', comparator: 'USA' },
  ];

  const result = injectRisonFiltersIntelligently(
    risonFilters,
    mockNativeFilters,
    mockDataMask,
  );

  expect(result.updatedDataMask.filter_1.extraFormData).toEqual({
    filters: [{ col: 'country', op: 'IN', val: ['USA'] }],
  });
});

test('should set extraFormData for auto-application on IN filters', () => {
  const risonFilters: RisonFilter[] = [
    { subject: 'country', operator: 'IN', comparator: ['USA', 'Canada'] },
  ];

  const result = injectRisonFiltersIntelligently(
    risonFilters,
    mockNativeFilters,
    mockDataMask,
  );

  expect(result.updatedDataMask.filter_1.filterState?.value).toEqual([
    'USA',
    'Canada',
  ]);
  expect(result.updatedDataMask.filter_1.extraFormData).toEqual({
    filters: [{ col: 'country', op: 'IN', val: ['USA', 'Canada'] }],
  });
});

test('should set extraFormData for auto-application on BETWEEN filters', () => {
  const risonFilters: RisonFilter[] = [
    { subject: 'year', operator: 'BETWEEN', comparator: [2020, 2024] },
  ];

  const result = injectRisonFiltersIntelligently(
    risonFilters,
    mockNativeFilters,
    mockDataMask,
  );

  expect(result.updatedDataMask.filter_2.filterState?.value).toEqual([
    2020, 2024,
  ]);
  expect(result.updatedDataMask.filter_2.extraFormData).toEqual({
    filters: [
      { col: 'year', op: '>=', val: 2020 },
      { col: 'year', op: '<=', val: 2024 },
    ],
  });
});

test('should handle mixed matched and unmatched filters', () => {
  const risonFilters: RisonFilter[] = [
    { subject: 'country', operator: '==', comparator: 'USA' },
    { subject: 'category', operator: '==', comparator: 'Sales' },
  ];

  const result = injectRisonFiltersIntelligently(
    risonFilters,
    mockNativeFilters,
    mockDataMask,
  );

  expect(result.updatedDataMask.filter_1.filterState?.value).toEqual(['USA']);
  expect(result.unmatchedFilters).toHaveLength(1);
  expect(result.unmatchedFilters[0].subject).toBe('category');
});

test('should convert filters to adhoc format', () => {
  const risonFilters: RisonFilter[] = [
    { subject: 'country', operator: '==', comparator: 'USA' },
  ];

  const adhocFilters = risonToAdhocFilters(risonFilters);

  expect(adhocFilters).toHaveLength(1);
  expect(adhocFilters[0]).toMatchObject({
    expressionType: 'SIMPLE',
    clause: 'WHERE',
    subject: 'country',
    operator: '==',
    comparator: 'USA',
  });
});

test('should convert filters to Rison string', () => {
  const filters: RisonFilter[] = [
    { subject: 'country', operator: '==', comparator: 'USA' },
  ];

  const result = risonFiltersToString(filters);
  expect(result).toBe('(country:USA)');
});

test('should convert IN filters to Rison string', () => {
  const filters: RisonFilter[] = [
    { subject: 'country', operator: 'IN', comparator: ['USA', 'Canada'] },
  ];

  const result = risonFiltersToString(filters);
  expect(result).toBe('(country:!(USA,Canada))');
});

test('should return empty string for empty filters', () => {
  expect(risonFiltersToString([])).toBe('');
});

test('risonFiltersToExtraFormDataFilters expands BETWEEN into two clauses', () => {
  const filters: RisonFilter[] = [
    { subject: 'country', operator: '==', comparator: 'USA' },
    { subject: 'year', operator: 'BETWEEN', comparator: [2020, 2024] },
  ];

  expect(risonFiltersToExtraFormDataFilters(filters)).toEqual([
    { col: 'country', op: 'IN', val: ['USA'] },
    { col: 'year', op: '>=', val: 2020 },
    { col: 'year', op: '<=', val: 2024 },
  ]);
});

test('updateUrlWithUnmatchedFilters goes through history when supplied', () => {
  const replace = jest.fn();
  const history = { replace };

  // Seed the URL so the function has something to read.
  const originalLocation = window.location.href;
  window.history.replaceState({}, '', '/superset/dashboard/1/?f=(country:USA)');

  updateUrlWithUnmatchedFilters(
    [{ subject: 'region', operator: '==', comparator: 'EMEA' }],
    history,
  );

  expect(replace).toHaveBeenCalledTimes(1);
  const [[call]] = replace.mock.calls;
  expect(call.pathname).toBe('/superset/dashboard/1/');
  expect(call.search).toContain('f=');
  expect(call.search).toContain('region');

  // Restore.
  window.history.replaceState({}, '', originalLocation);
});

test('updateUrlWithUnmatchedFilters drops f= when no unmatched remain', () => {
  const replace = jest.fn();
  const originalLocation = window.location.href;
  window.history.replaceState({}, '', '/superset/dashboard/1/?f=(country:USA)');

  updateUrlWithUnmatchedFilters([], { replace });

  expect(replace).toHaveBeenCalledTimes(1);
  expect(replace.mock.calls[0][0].search).toBe('');

  window.history.replaceState({}, '', originalLocation);
});

test('updateUrlWithUnmatchedFilters cleanup is observable by history readers', () => {
  // Validates PR review item #3: the URL cleanup must go through a path
  // that downstream history-readers (e.g. publishDataMask) observe. The
  // raw window.history.replaceState fallback alone left react-router's
  // history.location.search stale, causing publishDataMask to re-append
  // the original f= on the next interaction.
  //
  // Stand in for react-router's history with a fake whose `.location`
  // updates synchronously when .replace is called — same contract as
  // react-router-dom's history.replace.
  const fakeHistory = {
    location: {
      pathname: '/superset/dashboard/1/',
      search: '?f=(country:USA)',
    },
    replace(next: { pathname: string; search: string }) {
      this.location = next;
    },
  };
  const originalLocation = window.location.href;
  window.history.replaceState({}, '', '/superset/dashboard/1/?f=(country:USA)');

  updateUrlWithUnmatchedFilters(
    [{ subject: 'sales', operator: '>', comparator: 1000 }],
    fakeHistory,
  );

  // After cleanup, a reader of history.location.search (the same path
  // publishDataMask uses) must NOT see the original matched filter.
  expect(fakeHistory.location.search).not.toContain('country');
  expect(fakeHistory.location.search).toContain('sales');

  window.history.replaceState({}, '', originalLocation);
});

test('updateUrlWithUnmatchedFilters keeps the URL anchor', () => {
  const replace = jest.fn();
  const originalLocation = window.location.href;
  window.history.replaceState(
    {},
    '',
    '/superset/dashboard/1/?f=(NOT:(Country:USA))#TAB-x',
  );

  updateUrlWithUnmatchedFilters(
    [{ subject: 'country', operator: '!=', comparator: 'USA' }],
    { replace },
  );

  expect(replace).toHaveBeenCalledTimes(1);
  expect(replace.mock.calls[0][0].hash).toBe('#TAB-x');
  expect(window.location.hash).toBe('#TAB-x');

  window.history.replaceState({}, '', originalLocation);
});

test('updateUrlWithUnmatchedFilters hands the router a path without the app root', () => {
  // The router has `basename={applicationRoot()}` and adds the root again.
  mockApplicationRoot.mockReturnValue('/superset');
  const replace = jest.fn();
  const originalLocation = window.location.href;
  window.history.replaceState(
    {},
    '',
    '/superset/dashboard/1/?f=(NOT:(Country:USA))',
  );

  updateUrlWithUnmatchedFilters(
    [{ subject: 'country', operator: '!=', comparator: 'USA' }],
    { replace },
  );

  expect(replace.mock.calls[0][0].pathname).toBe('/dashboard/1/');
  expect(window.location.pathname).toBe('/superset/dashboard/1/');

  window.history.replaceState({}, '', originalLocation);
});

test('matchedNativeFilter is set for injected and routed clauses only', () => {
  expect(
    injectRisonFiltersIntelligently(
      parseRisonFilters('(country:USA)'),
      mockNativeFilters,
      mockDataMask,
    ).matchedNativeFilter,
  ).toBe(true);
  expect(
    injectRisonFiltersIntelligently(
      parseRisonFilters('(NOT:(Country:USA))'),
      mockNativeFilters,
      mockDataMask,
    ).matchedNativeFilter,
  ).toBe(true);
  expect(
    injectRisonFiltersIntelligently(
      parseRisonFilters('(region:EMEA)'),
      mockNativeFilters,
      mockDataMask,
    ).matchedNativeFilter,
  ).toBe(false);
});

// Same clauses the same number of times, in any order.
const expectSameClauses = (actual: RisonFilter[], expected: RisonFilter[]) => {
  const sorted = (filters: RisonFilter[]) =>
    filters
      .map(({ subject, operator, comparator }) =>
        JSON.stringify([subject, operator, comparator]),
      )
      .sort();
  expect(sorted(actual)).toEqual(sorted(expected));
};

test('several clauses on one column read back after encoding', () => {
  const cases: RisonFilter[][] = [
    [
      { subject: 'country', operator: '!=', comparator: 'USA' },
      { subject: 'country', operator: '!=', comparator: 'Canada' },
    ],
    [
      { subject: 'year', operator: '>=', comparator: 2000 },
      { subject: 'year', operator: '<', comparator: 2010 },
    ],
    [
      { subject: 'country', operator: 'IN', comparator: ['USA', 'FR'] },
      { subject: 'country', operator: '==', comparator: 'USA' },
      { subject: 'country', operator: 'NOT LIKE', comparator: 'U%' },
      { subject: 'country', operator: 'NOT IN', comparator: ['DE'] },
      { subject: 'region', operator: '==', comparator: 'EMEA' },
    ],
  ];
  cases.forEach(filters => {
    expectSameClauses(
      parseRisonFilters(risonFiltersToString(filters)),
      filters,
    );
  });
});

test('clauses that fit one entry per column are encoded without AND', () => {
  expect(
    risonFiltersToString([
      { subject: 'country', operator: '!=', comparator: 'USA' },
      { subject: 'region', operator: '==', comparator: 'EMEA' },
    ]),
  ).toBe('(NOT:(country:USA),region:EMEA)');
});

test('a second clause on a taken column goes into AND', () => {
  expect(
    risonFiltersToString([
      { subject: 'country', operator: '!=', comparator: 'USA' },
      { subject: 'country', operator: '!=', comparator: 'Canada' },
    ]),
  ).toBe('(AND:!((NOT:(country:Canada))),NOT:(country:USA))');
});

test('a clause that repeats an earlier one is encoded once', () => {
  const { unmatchedFilters } = injectRisonFiltersIntelligently(
    parseRisonFilters('(NOT:(Country:USA,country:USA))'),
    mockNativeFilters,
    mockDataMask,
  );
  expect(risonFiltersToString(unmatchedFilters)).toBe('(NOT:(country:USA))');
});

test('parses extra clauses on a column from AND', () => {
  expectSameClauses(
    parseRisonFilters(
      '(year:(gte:2000),AND:!((year:(lt:2010)),(NOT:(country:Canada))),NOT:(country:USA))',
    ),
    [
      { subject: 'year', operator: '>=', comparator: 2000 },
      { subject: 'year', operator: '<', comparator: 2010 },
      { subject: 'country', operator: '!=', comparator: 'USA' },
      { subject: 'country', operator: '!=', comparator: 'Canada' },
    ],
  );
});

test('ignores AND branches that are not objects', () => {
  expect(parseRisonFilters('(region:EMEA,AND:!(x,!(1)))')).toEqual([
    { subject: 'region', operator: '==', comparator: 'EMEA' },
  ]);
});

test('warns when AND holds something other than an array', () => {
  const warn = jest.spyOn(console, 'warn').mockImplementation(() => {});
  try {
    expect(parseRisonFilters('(region:EMEA,AND:(country:USA))')).toEqual([
      { subject: 'region', operator: '==', comparator: 'EMEA' },
    ]);
    expect(warn).toHaveBeenCalledTimes(1);
    expect(warn).toHaveBeenCalledWith(
      'Ignoring unsupported Rison AND condition',
    );
  } finally {
    warn.mockRestore();
  }
});

test('ignores a top-level array instead of reading its positions as columns', () => {
  expect(parseRisonFilters('!(1,2)')).toEqual([]);
});

const injectOne = (filter: RisonFilter, nativeFilters = mockNativeFilters) =>
  injectRisonFiltersIntelligently([filter], nativeFilters, mockDataMask);

// What a matched native filter is left with when its clause goes to URL
// Filters, so its default isn't AND-ed with the clause. A range filter gets
// [null, null], since a null value would show its default again.
const clearedEntry = (id: string, value: (number | null)[] | null = null) => ({
  ...mockDataMask[id],
  id,
  filterState: { value },
  extraFormData: {},
});

test.each([
  ['BETWEEN', [2020, 2024], [2020, 2024]],
  ['>=', 2020, [2020, null]],
  ['<=', 2024, [null, 2024]],
  ['==', 2024, [2024, 2024]],
] as [string, RisonFilter['comparator'], (number | null)[]][])(
  'range filter takes %s as a [min, max] tuple',
  (operator, comparator, expected) => {
    const result = injectOne({ subject: 'year', operator, comparator });

    expect(result.unmatchedFilters).toEqual([]);
    expect(result.updatedDataMask.filter_2.filterState?.value).toEqual(
      expected,
    );
  },
);

test('range filter extraFormData matches what RangeFilterPlugin emits', () => {
  expect(
    injectOne({ subject: 'year', operator: '>=', comparator: 2020 })
      .updatedDataMask.filter_2.extraFormData,
  ).toEqual({ filters: [{ col: 'year', op: '>=', val: 2020 }] });
  expect(
    injectOne({ subject: 'year', operator: '==', comparator: 2024 })
      .updatedDataMask.filter_2.extraFormData,
  ).toEqual({ filters: [{ col: 'year', op: '==', val: 2024 }] });
});

test.each([
  ['>', 2020],
  ['<', 2024],
  ['LIKE', '20%'],
  ['!=', 2024],
  ['IN', [2020, 2024]],
  ['==', 'twenty'],
  ['BETWEEN', ['a', 'b']],
  ['BETWEEN', [50, 20]],
] as [string, RisonFilter['comparator']][])(
  'range filter leaves %s %p to the URL Filters path',
  (operator, comparator) => {
    const filter = { subject: 'year', operator, comparator };
    const result = injectOne(filter);

    expect(result.unmatchedFilters).toEqual([filter]);
    expect(result.updatedDataMask.filter_2).toEqual(
      clearedEntry('filter_2', [null, null]),
    );
  },
);

test('single-value range filter only takes the operator its mode shows', () => {
  const singleValueFilters = (enableSingleValue: number): PartialFilters => ({
    score: {
      id: 'score',
      targets: [{ column: { name: 'score' }, datasetId: 1 }],
      filterType: 'filter_range',
      controlValues: { enableSingleValue },
    },
  });
  const between = {
    subject: 'score',
    operator: 'BETWEEN',
    comparator: [1, 5],
  };
  const gte = { subject: 'score', operator: '>=', comparator: 1 };
  const lte = { subject: 'score', operator: '<=', comparator: 5 };
  const eq = { subject: 'score', operator: '==', comparator: 3 };
  // SingleValueType: Minimum = 0, Exact = 1, Maximum = 2
  const accepted = (mode: number, filter: RisonFilter) =>
    injectOne(filter, singleValueFilters(mode)).unmatchedFilters.length === 0;

  expect([between, gte, lte, eq].map(f => accepted(0, f))).toEqual([
    false,
    true,
    false,
    false,
  ]);
  expect([between, gte, lte, eq].map(f => accepted(1, f))).toEqual([
    false,
    false,
    false,
    true,
  ]);
  expect([between, gte, lte, eq].map(f => accepted(2, f))).toEqual([
    false,
    false,
    true,
    false,
  ]);
});

test.each([
  ['!=', 'USA'],
  ['NOT IN', ['USA', 'Canada']],
  ['>', 'M'],
  ['LIKE', 'U%'],
  ['NOT LIKE', 'U%'],
] as [string, RisonFilter['comparator']][])(
  'select filter leaves %s to the URL Filters path instead of showing it as IN',
  (operator, comparator) => {
    const filter = { subject: 'country', operator, comparator };
    const result = injectOne(filter);

    expect(result.unmatchedFilters).toEqual([filter]);
    expect(result.updatedDataMask.filter_1).toEqual(clearedEntry('filter_1'));
  },
);

test.each([
  [{ inverseSelection: true }, 'USA'],
  [{ operatorType: SelectFilterOperatorType.Contains }, 'USA'],
  [{ operatorType: SelectFilterOperatorType.StartsWith }, 'USA'],
  [{ multiSelect: false }, ['USA', 'Canada']],
])(
  'select filter with %p routes %p to URL Filters',
  (controlValues, comparator) => {
    const filter = { subject: 'country', operator: 'IN', comparator };
    const result = injectOne(filter, {
      filter_1: { ...mockNativeFilters.filter_1, controlValues },
    });

    expect(result.unmatchedFilters).toEqual([filter]);
    expect(result.updatedDataMask.filter_1).toEqual(clearedEntry('filter_1'));
  },
);

test.each([
  [{ operatorType: SelectFilterOperatorType.Exact }, ['USA', 'Canada']],
  [{ operatorType: null }, 'USA'],
  [{ multiSelect: false }, 'USA'],
  [{ multiSelect: false }, ['USA']],
])('select filter with %p shows %p itself', (controlValues, comparator) => {
  const result = injectOne(
    { subject: 'country', operator: 'IN', comparator },
    { filter_1: { ...mockNativeFilters.filter_1, controlValues } },
  );

  expect(result.unmatchedFilters).toEqual([]);
  expect(result.updatedDataMask.filter_1.filterState?.value).toEqual(
    Array.isArray(comparator) ? comparator : [comparator],
  );
});

test('a routed clause uses the native filter column spelling', () => {
  const result = injectRisonFiltersIntelligently(
    parseRisonFilters("(Country:(like:'U%'))"),
    mockNativeFilters,
    mockDataMask,
  );

  expect(result.unmatchedFilters).toEqual([
    { subject: 'country', operator: 'LIKE', comparator: 'U%' },
  ]);
});

test('a routed clause does not clear a value another clause injected', () => {
  const result = injectRisonFiltersIntelligently(
    [
      { subject: 'country', operator: 'IN', comparator: ['Canada'] },
      { subject: 'country', operator: '!=', comparator: 'USA' },
    ],
    mockNativeFilters,
    mockDataMask,
  );

  expect(result.unmatchedFilters).toEqual([
    { subject: 'country', operator: '!=', comparator: 'USA' },
  ]);
  expect(result.updatedDataMask.filter_1.filterState?.value).toEqual([
    'Canada',
  ]);
});

const hydrateWith = (
  nativeFilterConfig: FilterConfiguration,
  dataMask: DataMaskStateWithId,
) =>
  dataMaskReducer({}, {
    type: HYDRATE_DASHBOARD,
    data: {
      dashboardInfo: {
        metadata: { native_filter_configuration: nativeFilterConfig },
      },
      dataMask,
    },
  } as Parameters<typeof dataMaskReducer>[1]);

const defaultedCountryFilter = (enableEmptyFilter: boolean) =>
  ({
    ...mockNativeFilters.filter_1,
    name: 'country',
    controlValues: { enableEmptyFilter },
    defaultDataMask: {
      filterState: { value: ['USA'] },
      extraFormData: { filters: [{ col: 'country', op: 'IN', val: ['USA'] }] },
    },
  }) as unknown as FilterConfiguration[number];

test('a routed clause replaces the native filter default instead of AND-ing with it', () => {
  const filter = defaultedCountryFilter(false);
  const result = injectRisonFiltersIntelligently(
    parseRisonFilters('(NOT:(country:USA))'),
    { filter_1: filter },
    {},
  );

  expect(result.unmatchedFilters).toEqual([
    { subject: 'country', operator: '!=', comparator: 'USA' },
  ]);
  const hydrated = hydrateWith([filter], result.updatedDataMask);
  expect(hydrated.filter_1.filterState?.value).toBeNull();
  expect(hydrated.filter_1.extraFormData).toEqual({});
});

test('a required native filter keeps its default when its clause is routed', () => {
  const filter = defaultedCountryFilter(true);
  const result = injectRisonFiltersIntelligently(
    parseRisonFilters('(NOT:(country:USA))'),
    { filter_1: filter },
    {},
  );

  expect(result.unmatchedFilters).toHaveLength(1);
  expect(result.updatedDataMask.filter_1).toBeUndefined();
  const hydrated = hydrateWith([filter], result.updatedDataMask);
  expect(hydrated.filter_1.filterState?.value).toEqual(['USA']);
});

test('NOT on a select-filter column applies through the URL Filters path', () => {
  const result = injectRisonFiltersIntelligently(
    parseRisonFilters('(NOT:(country:USA),year:2024)'),
    mockNativeFilters,
    mockDataMask,
  );

  expect(result.unmatchedFilters).toEqual([
    { subject: 'country', operator: '!=', comparator: 'USA' },
  ]);
  expect(risonFiltersToExtraFormDataFilters(result.unmatchedFilters)).toEqual([
    { col: 'country', op: '!=', val: 'USA' },
  ]);
  expect(risonFiltersToString(result.unmatchedFilters)).toBe(
    '(NOT:(country:USA))',
  );
});

const multiTargetFilters = (filterType: string): PartialFilters => ({
  shared: {
    id: 'shared',
    targets: [
      { column: { name: 'country' }, datasetId: 1 },
      { column: { name: 'Nation' }, datasetId: 2 },
    ],
    filterType,
  },
});

test('a clause on the first target of a multi-target filter is injected', () => {
  const result = injectOne(
    { subject: 'country', operator: '==', comparator: 'USA' },
    multiTargetFilters('filter_select'),
  );

  expect(result.unmatchedFilters).toEqual([]);
  expect(result.updatedDataMask.shared.extraFormData).toEqual({
    filters: [{ col: 'country', op: 'IN', val: ['USA'] }],
  });
});

test.each([
  ['filter_select', '==', 'USA'],
  ['filter_range', '>=', 5],
])(
  'a %s clause on a second target goes to URL Filters under that column',
  (filterType, operator, comparator) => {
    const result = injectOne(
      { subject: 'nation', operator, comparator },
      multiTargetFilters(filterType),
    );

    expect(result.matchedNativeFilter).toBe(true);
    expect(result.unmatchedFilters).toEqual([
      { subject: 'Nation', operator, comparator },
    ]);
    expect(result.updatedDataMask.shared.filterState).toEqual({
      value: filterType === 'filter_range' ? [null, null] : null,
    });
    expect(result.updatedDataMask.shared.extraFormData).toEqual({});
  },
);

test('a routed clause on a second target keeps that target column', () => {
  const result = injectOne(
    { subject: 'nation', operator: '!=', comparator: 'USA' },
    multiTargetFilters('filter_select'),
  );

  expect(result.unmatchedFilters).toEqual([
    { subject: 'Nation', operator: '!=', comparator: 'USA' },
  ]);
});

test.each(['(country:USA,nation:USA)', '(nation:USA,country:USA)'])(
  'clauses on two targets of one native filter are both kept: %s',
  url => {
    const result = injectRisonFiltersIntelligently(
      parseRisonFilters(url),
      multiTargetFilters('filter_select'),
      {},
    );

    expect(result.updatedDataMask.shared.extraFormData).toEqual({
      filters: [{ col: 'country', op: 'IN', val: ['USA'] }],
    });
    expect(result.unmatchedFilters).toEqual([
      { subject: 'Nation', operator: '==', comparator: 'USA' },
    ]);
  },
);

test.each([
  '(country:!(USA,Canada),AND:!((country:!(Canada,FR))))',
  '(country:!(USA,Canada),AND:!((Country:!(Canada,FR))))',
])('a second clause on one native filter goes to URL Filters: %s', url => {
  const result = injectRisonFiltersIntelligently(
    parseRisonFilters(url),
    mockNativeFilters,
    mockDataMask,
  );

  expect(result.matchedNativeFilter).toBe(true);
  expect(result.updatedDataMask.filter_1).toMatchObject({
    filterState: { value: ['USA', 'Canada'] },
    extraFormData: {
      filters: [{ col: 'country', op: 'IN', val: ['USA', 'Canada'] }],
    },
  });
  expect(result.unmatchedFilters).toEqual([
    { subject: 'country', operator: 'IN', comparator: ['Canada', 'FR'] },
  ]);
  expect(risonFiltersToString(result.unmatchedFilters)).toBe(
    '(country:!(Canada,FR))',
  );
});

test('a clause that repeats the one a native filter shows is not routed', () => {
  const result = injectRisonFiltersIntelligently(
    parseRisonFilters('(country:USA,Country:!(USA))'),
    mockNativeFilters,
    mockDataMask,
  );

  expect(result.updatedDataMask.filter_1.filterState?.value).toEqual(['USA']);
  expect(result.unmatchedFilters).toEqual([]);
});

const nationOnlyFilter: PartialFilters = {
  nation: {
    id: 'nation',
    targets: [{ column: { name: 'Nation' }, datasetId: 2 }],
    filterType: 'filter_select',
  },
};

test.each([
  [
    'multi-target filter first',
    { ...multiTargetFilters('filter_select'), ...nationOnlyFilter },
  ],
  [
    'multi-target filter last',
    { ...nationOnlyFilter, ...multiTargetFilters('filter_select') },
  ],
])(
  'a first-target match wins over a later-target match: %s',
  (_, nativeFilters) => {
    const result = injectRisonFiltersIntelligently(
      parseRisonFilters('(nation:USA)'),
      nativeFilters,
      {},
    );

    expect(result.unmatchedFilters).toEqual([]);
    expect(result.updatedDataMask.nation.extraFormData).toEqual({
      filters: [{ col: 'Nation', op: 'IN', val: ['USA'] }],
    });
    expect(result.updatedDataMask.shared).toBeUndefined();
  },
);

const restoredMask = (
  id: string,
  col: string,
  val: string[],
): DataMaskStateWithId => ({
  [id]: {
    id,
    filterState: { value: val },
    extraFormData: { filters: [{ col, op: 'IN', val }] },
    ownState: {},
  },
});

test('reloading the rewritten URL keeps the first-target clause beside a routed one', () => {
  const nativeFilters = multiTargetFilters('filter_select');
  const firstLoad = injectRisonFiltersIntelligently(
    parseRisonFilters('(country:USA,nation:USA)'),
    nativeFilters,
    {},
  );
  const rewrittenUrl = risonFiltersToString(firstLoad.unmatchedFilters);
  expect(rewrittenUrl).toBe('(Nation:USA)');

  // The filter key restores the native filter's value on reload.
  const reload = injectRisonFiltersIntelligently(
    parseRisonFilters(rewrittenUrl),
    nativeFilters,
    firstLoad.updatedDataMask,
  );
  expect(reload.updatedDataMask).toEqual(firstLoad.updatedDataMask);
  expect(reload.unmatchedFilters).toEqual(firstLoad.unmatchedFilters);
});

test('reloading keeps a value picked by hand beside a later-target clause', () => {
  const picked = restoredMask('shared', 'country', ['FR']);
  const result = injectRisonFiltersIntelligently(
    parseRisonFilters('(Nation:USA)'),
    multiTargetFilters('filter_select'),
    picked,
  );

  expect(result.updatedDataMask).toEqual(picked);
  expect(result.unmatchedFilters).toHaveLength(1);
});

test('a later-target clause on a required filter keeps the default', () => {
  const filter = {
    ...defaultedCountryFilter(true),
    ...multiTargetFilters('filter_select').shared,
  } as FilterConfiguration[number];
  const result = injectRisonFiltersIntelligently(
    parseRisonFilters('(nation:USA)'),
    { shared: filter },
    {},
  );

  expect(result.unmatchedFilters).toEqual([
    { subject: 'Nation', operator: '==', comparator: 'USA' },
  ]);
  expect(result.updatedDataMask.shared).toBeUndefined();
  const hydrated = hydrateWith([filter], result.updatedDataMask);
  expect(hydrated.shared.filterState?.value).toEqual(['USA']);
});

test.each([
  ['one operator object', '(year:(gte:2020,lte:2024))'],
  ['the upper bound first', '(year:(lte:2024,gte:2020))'],
  ['an AND branch', '(year:(gte:2020),AND:!((year:(lte:2024))))'],
  ['another spelling', '(year:(gte:2020),Year:(lte:2024))'],
  [
    'a repeated bound',
    '(year:(gte:2020,lte:2024),AND:!((year:(gte:2020)),(year:(lte:2024))))',
  ],
  [
    'the same range repeated as a between',
    '(year:(gte:2020,lte:2024),AND:!((year:(between:!(2020,2024)))))',
  ],
])('two inclusive bounds fill a range filter: %s', (_, url) => {
  const result = injectRisonFiltersIntelligently(
    parseRisonFilters(url),
    mockNativeFilters,
    mockDataMask,
  );

  expect(result.updatedDataMask.filter_2.filterState?.value).toEqual([
    2020, 2024,
  ]);
  expect(result.updatedDataMask.filter_2.extraFormData).toEqual({
    filters: [
      { col: 'year', op: '>=', val: 2020 },
      { col: 'year', op: '<=', val: 2024 },
    ],
  });
  expect(result.unmatchedFilters).toEqual([]);
});

test('a repeated bound is not routed when both bounds are the same value', () => {
  const result = injectRisonFiltersIntelligently(
    parseRisonFilters('(year:(gte:2020,lte:2020),AND:!((year:(gte:2020))))'),
    mockNativeFilters,
    mockDataMask,
  );

  expect(result.updatedDataMask.filter_2.filterState?.value).toEqual([
    2020, 2020,
  ]);
  expect(result.updatedDataMask.filter_2.extraFormData).toEqual({
    filters: [{ col: 'year', op: '==', val: 2020 }],
  });
  expect(result.unmatchedFilters).toEqual([]);
});

test.each([
  ['strict upper', '(year:(gte:2020,lt:2024))', [2020, null], ['<']],
  ['strict lower', '(year:(gt:2020,lte:2024))', [null, 2024], ['>']],
  ['both strict', '(year:(gt:2020,lt:2024))', [null, null], ['>', '<']],
  ['min above max', '(year:(gte:2024,lte:2020))', [2024, null], ['<=']],
  ['text bound', "(year:(gte:2020,lte:'2024'))", [2020, null], ['<=']],
  [
    'two lower bounds',
    '(year:(gte:2020),Year:(gte:2021))',
    [2020, null],
    ['>='],
  ],
  [
    'a bound beside a between',
    '(year:(between:!(2020,2024)),Year:(gte:2021,lte:2023))',
    [2020, 2024],
    ['>=', '<='],
  ],
  [
    'a third bound beside a combined range',
    '(year:(gte:2020,lte:2024),Year:(lte:2023))',
    [2020, 2024],
    ['<='],
  ],
])(
  'range filter bounds that do not make one range go to URL Filters: %s',
  (_, url, shown, routed) => {
    const result = injectRisonFiltersIntelligently(
      parseRisonFilters(url),
      mockNativeFilters,
      mockDataMask,
    );

    expect(result.updatedDataMask.filter_2.filterState?.value).toEqual(shown);
    expect(result.unmatchedFilters.map(({ operator }) => operator)).toEqual(
      routed,
    );
  },
);

test.each([
  ['Minimum', 0, [2020, null], '<='],
  ['Maximum', 2, [null, 2024], '>='],
])(
  'a range filter limited to one value does not combine bounds: %s',
  (_, enableSingleValue, shown, routed) => {
    const result = injectRisonFiltersIntelligently(
      parseRisonFilters('(year:(gte:2020,lte:2024))'),
      {
        filter_2: {
          ...mockNativeFilters.filter_2,
          controlValues: { enableSingleValue },
        },
      },
      {},
    );

    expect(result.updatedDataMask.filter_2.filterState?.value).toEqual(shown);
    expect(result.unmatchedFilters.map(({ operator }) => operator)).toEqual([
      routed,
    ]);
  },
);

test('two bounds only combine on a range filter', () => {
  const result = injectRisonFiltersIntelligently(
    parseRisonFilters('(year:(gte:2020,lte:2024))'),
    { filter_2: { ...mockNativeFilters.filter_2, filterType: 'other' } },
    {},
  );

  expect(result.updatedDataMask.filter_2.filterState?.value).toEqual([2020]);
  expect(result.unmatchedFilters).toHaveLength(1);
});

// Known limit: the rewritten URL holds only the routed clause, and nothing
// marks it as routed, so a reload handles it like a freshly opened link.
test.each([
  [
    'a second clause replaces the first',
    '(country:USA,AND:!((country:FR)))',
    ['FR'],
  ],
  [
    'a clause the filter cannot show clears it',
    '(country:USA,NOT:(country:FR))',
    null,
  ],
])(
  'known limit on reload, two clauses on one column: %s',
  (_, url, expected) => {
    const firstLoad = injectRisonFiltersIntelligently(
      parseRisonFilters(url),
      mockNativeFilters,
      mockDataMask,
    );
    expect(firstLoad.updatedDataMask.filter_1.filterState?.value).toEqual([
      'USA',
    ]);

    const reload = injectRisonFiltersIntelligently(
      parseRisonFilters(risonFiltersToString(firstLoad.unmatchedFilters)),
      mockNativeFilters,
      firstLoad.updatedDataMask,
    );
    expect(reload.updatedDataMask.filter_1.filterState?.value).toEqual(
      expected,
    );
  },
);

test.each([
  [
    'two inclusive bounds survive, since nothing is left in the URL',
    '(year:(gte:2020,lte:2024))',
    [2020, 2024],
    '',
    [2020, 2024],
  ],
  [
    'known limit: a strict second bound clears the first one',
    '(year:(gte:2020,lt:2024))',
    [2020, null],
    '(year:(lt:2024))',
    [null, null],
  ],
  [
    'between survives, since nothing is left in the URL',
    '(year:(between:!(2020,2024)))',
    [2020, 2024],
    '',
    [2020, 2024],
  ],
])(
  'a range written in the URL, then reloaded: %s',
  (_, url, loaded, rewrittenUrl, reloaded) => {
    const firstLoad = injectRisonFiltersIntelligently(
      parseRisonFilters(url),
      mockNativeFilters,
      mockDataMask,
    );
    expect(firstLoad.updatedDataMask.filter_2.filterState?.value).toEqual(
      loaded,
    );
    const rewritten = risonFiltersToString(firstLoad.unmatchedFilters);
    expect(rewritten).toBe(rewrittenUrl);

    const reload = injectRisonFiltersIntelligently(
      parseRisonFilters(rewritten),
      mockNativeFilters,
      firstLoad.updatedDataMask,
    );
    expect(reload.updatedDataMask.filter_2.filterState?.value).toEqual(
      reloaded,
    );
  },
);

const yearClause = { filters: [{ col: 'year', op: '>=' as const, val: 2020 }] };

test.each([
  [
    'keeps a non-empty restored range',
    [2020, null],
    { filterState: { value: [2020, null] }, extraFormData: yearClause },
  ],
  [
    'clears a range that is already empty',
    [null, null],
    { filterState: { value: [null, null] }, extraFormData: {} },
  ],
])('a later-target clause on a range filter %s', (_, restored, expected) => {
  const result = injectRisonFiltersIntelligently(
    parseRisonFilters('(nation:(gte:5))'),
    multiTargetFilters('filter_range'),
    {
      shared: {
        id: 'shared',
        filterState: { value: restored },
        extraFormData: yearClause,
        ownState: {},
      },
    },
  );

  expect(result.unmatchedFilters).toEqual([
    { subject: 'Nation', operator: '>=', comparator: 5 },
  ]);
  expect(result.updatedDataMask.shared).toEqual(
    expect.objectContaining(expected),
  );
});
