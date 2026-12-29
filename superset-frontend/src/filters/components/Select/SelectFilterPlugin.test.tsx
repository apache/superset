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
import { useCallback, useState } from 'react';
import {
  AppSection,
  Behavior,
  ChartProps,
  type DataMask,
  type FilterState,
} from '@superset-ui/core';
import { supersetTheme } from '@apache-superset/core/theme';
import { Drawer, Popover } from '@superset-ui/core/components';
import {
  act,
  fireEvent,
  render,
  screen,
  userEvent,
  waitFor,
} from 'spec/helpers/testing-library';
import { NULL_STRING } from 'src/utils/common';
import { FilterBarOrientation } from 'src/dashboard/types';
import SelectFilterPlugin from './SelectFilterPlugin';
import transformProps from './transformProps';
import {
  SelectFilterOperatorType,
  PluginFilterSelectChartProps,
  PluginFilterSelectProps,
  PluginFilterSelectQueryFormData,
} from './types';

jest.useFakeTimers({ advanceTimers: true });

const selectMultipleProps = {
  formData: {
    sortAscending: true,
    creatable: false,
    multiSelect: true,
    enableEmptyFilter: true,
    defaultToFirstItem: false,
    inverseSelection: false,
    searchAllOptions: false,
    datasource: '3__table',
    groupby: ['gender'],
    adhocFilters: [],
    extraFilters: [],
    extraFormData: {},
    granularitySqla: 'ds',
    metrics: ['count'],
    rowLimit: 1000,
    showSearch: true,
    defaultValue: ['boy'],
    timeRangeEndpoints: ['inclusive', 'exclusive'],
    urlParams: {},
    vizType: 'filter_select',
    inputRef: { current: null },
    nativeFilterId: 'test-filter',
  },
  height: 20,
  width: 220,
  hooks: {},
  ownState: {},
  filterState: { value: ['boy'] },
  queriesData: [
    {
      rowcount: 2,
      colnames: ['gender'],
      coltypes: [1],
      data: [{ gender: 'boy' }, { gender: 'girl' }, { gender: null }],
      applied_filters: [{ column: 'gender' }],
      rejected_filters: [],
    },
  ],
  behaviors: [Behavior.NativeFilter],
  isRefreshing: false,
  appSection: AppSection.Dashboard,
};

type SelectTestOverrides = {
  formData?: Partial<PluginFilterSelectQueryFormData>;
  filterState?: Partial<FilterState>;
  setDataMask?: jest.Mock;
  filterBarOrientation?: FilterBarOrientation;
};

const buildSelectFilterProps = (overrides: SelectTestOverrides = {}) => {
  const chartProps = new ChartProps({
    ...selectMultipleProps,
    formData: { ...selectMultipleProps.formData, ...overrides.formData },
    ...(overrides.filterState !== undefined && {
      filterState: overrides.filterState,
    }),
    theme: supersetTheme,
  }) as PluginFilterSelectChartProps;

  return {
    ...transformProps(chartProps),
    appSection: AppSection.Dashboard,
    isRefreshing: false,
    setDataMask: overrides.setDataMask ?? jest.fn(),
    showOverflow: false,
    filterBarOrientation: overrides.filterBarOrientation,
  } as PluginFilterSelectProps;
};

const setDataMask = jest.fn();
const getWrapper = (props = {}) =>
  render(
    // @ts-expect-error
    <SelectFilterPlugin
      // @ts-expect-error
      {...transformProps({
        ...selectMultipleProps,
        formData: { ...selectMultipleProps.formData, ...props },
      })}
      setDataMask={setDataMask}
      showOverflow={false}
    />,
    {
      useRedux: true,
      initialState: {
        nativeFilters: {
          filters: {
            'test-filter': {
              name: 'Test Filter',
            },
          },
        },
        dataMask: {
          'test-filter': {
            extraFormData: {
              filters: [
                {
                  col: 'gender',
                  op: 'IN',
                  val: ['boy'],
                },
              ],
            },
            filterState: {
              value: ['boy'],
              label: 'boy',
              excludeFilterValues: true,
            },
          },
        },
      },
    },
  );

beforeEach(() => {
  jest.clearAllMocks();
});

test('Add multiple values with first render', async () => {
  getWrapper();
  expect(setDataMask).toHaveBeenCalledWith({
    extraFormData: {
      filters: [
        {
          col: 'gender',
          op: 'IN',
          val: ['boy'],
        },
      ],
    },
    filterState: {
      label: 'boy',
      value: ['boy'],
      excludeFilterValues: true,
    },
  });

  const [filterSelect] = screen.getAllByRole('combobox');
  await userEvent.click(filterSelect);
  await userEvent.click(screen.getByTitle('girl'));
  expect(
    await screen.findByRole('option', { name: /girl/i }),
  ).toBeInTheDocument();
  expect(setDataMask).toHaveBeenCalledWith({
    extraFormData: {
      filters: [
        {
          col: 'gender',
          op: 'IN',
          val: ['boy', 'girl'],
        },
      ],
    },
    filterState: {
      label: 'boy, girl',
      value: ['boy', 'girl'],
      excludeFilterValues: true,
    },
  });
});

test('Remove multiple values when required', async () => {
  getWrapper();
  await userEvent.click(
    screen.getByRole('img', {
      name: /close-circle/i,
      hidden: true,
    }),
  );
  expect(setDataMask).toHaveBeenCalledWith({
    extraFormData: {
      adhoc_filters: [
        {
          clause: 'WHERE',
          expressionType: 'SQL',
          sqlExpression: '1 = 0',
        },
      ],
    },
    filterState: {
      label: undefined,
      value: null,
      excludeFilterValues: true,
    },
  });
});

test('Remove multiple values when not required', async () => {
  getWrapper({ enableEmptyFilter: false });
  await userEvent.click(
    screen.getByRole('img', {
      name: /close-circle/i,
      hidden: true,
    }),
  );
  expect(setDataMask).toHaveBeenCalledWith({
    extraFormData: {},
    filterState: {
      label: undefined,
      value: null,
      excludeFilterValues: true,
    },
  });
});

test('Select single values with inverse', async () => {
  getWrapper({ multiSelect: false, inverseSelection: true });

  // Get the main filter select (second combobox)
  const [, filterSelect] = screen.getAllByRole('combobox');
  await userEvent.click(filterSelect);

  expect(await screen.findByTitle('girl')).toBeInTheDocument();
  await userEvent.click(screen.getByTitle('girl'));
  expect(setDataMask).toHaveBeenCalledWith({
    extraFormData: {
      filters: [
        {
          col: 'gender',
          op: 'NOT IN',
          val: ['girl'],
        },
      ],
    },
    filterState: {
      label: 'girl (excluded)',
      value: ['girl'],
      excludeFilterValues: true,
    },
  });
});

test('Select single null (empty) value', async () => {
  getWrapper();
  const [filterSelect] = screen.getAllByRole('combobox');
  await userEvent.click(filterSelect);
  expect(await screen.findByRole('combobox')).toBeInTheDocument();
  await userEvent.click(screen.getByTitle(NULL_STRING));
  expect(setDataMask).toHaveBeenLastCalledWith({
    extraFormData: {
      filters: [
        {
          col: 'gender',
          op: 'IN',
          val: ['boy', null],
        },
      ],
    },
    filterState: {
      label: `boy, ${NULL_STRING}`,
      value: ['boy', null],
      excludeFilterValues: true,
    },
  });
});

test('receives the correct filter when search all options', async () => {
  getWrapper({ searchAllOptions: true, multiSelect: false });
  const [filterSelect] = screen.getAllByRole('combobox');
  await userEvent.click(filterSelect);
  expect(await screen.findByRole('combobox')).toBeInTheDocument();
  await userEvent.click(screen.getByTitle('girl'));
  expect(setDataMask).toHaveBeenLastCalledWith(
    expect.objectContaining({
      extraFormData: {
        filters: [
          {
            col: 'gender',
            op: 'IN',
            val: ['girl'],
          },
        ],
      },
    }),
  );
});

test('number of fired queries when searching', async () => {
  getWrapper({ searchAllOptions: true });
  const [filterSelect] = screen.getAllByRole('combobox');
  await userEvent.click(filterSelect);
  expect(await screen.findByRole('combobox')).toBeInTheDocument();
  await userEvent.type(screen.getByRole('combobox'), 'a');
  await userEvent.tab();
  expect(setDataMask).toHaveBeenCalledTimes(2);
});

test('Select big int value', async () => {
  const bigValue = 1100924931345932234n;
  render(
    // @ts-expect-error
    <SelectFilterPlugin
      // @ts-expect-error
      {...transformProps({
        ...selectMultipleProps,
        formData: { ...selectMultipleProps.formData, groupby: 'bval' },
      })}
      coltypeMap={{ bval: 1 }}
      data={[{ bval: bigValue }]}
      setDataMask={jest.fn()}
      showOverflow={false}
    />,
    {
      useRedux: true,
      initialState: {
        nativeFilters: {
          filters: {
            'test-filter': {
              name: 'Test Filter',
            },
          },
        },
        dataMask: {
          'test-filter': {
            extraFormData: {},
            filterState: {
              value: [],
              label: '',
              excludeFilterValues: true,
            },
          },
        },
      },
    },
  );
  const [filterSelect] = screen.getAllByRole('combobox');
  await userEvent.click(filterSelect);
  expect(await screen.findByRole('combobox')).toBeInTheDocument();
  await userEvent.type(screen.getByRole('combobox'), '1');
  expect(
    await screen.findByRole('option', { name: String(bigValue) }),
  ).toBeInTheDocument();
});

test('Selecting a big int value updates the data mask without throwing', async () => {
  const bigValue = 284093548321816582n;
  const setBigIntDataMask = jest.fn();
  render(
    // @ts-expect-error
    <SelectFilterPlugin
      // @ts-expect-error
      {...transformProps({
        ...selectMultipleProps,
        formData: { ...selectMultipleProps.formData, groupby: 'bval' },
      })}
      coltypeMap={{ bval: 1 }}
      data={[{ bval: bigValue }]}
      setDataMask={setBigIntDataMask}
      showOverflow={false}
    />,
    {
      useRedux: true,
      initialState: {
        nativeFilters: {
          filters: { 'test-filter': { name: 'Test Filter' } },
        },
        dataMask: {
          'test-filter': {
            extraFormData: {},
            filterState: { value: [], label: '', excludeFilterValues: true },
          },
        },
      },
    },
  );
  await userEvent.click(screen.getAllByRole('combobox')[0]);
  await userEvent.click(
    await screen.findByRole('option', { name: String(bigValue) }),
  );

  await waitFor(() =>
    expect(setBigIntDataMask).toHaveBeenLastCalledWith(
      expect.objectContaining({
        filterState: expect.objectContaining({
          value: expect.arrayContaining([bigValue]),
        }),
      }),
    ),
  );
});

test('Is/Is Not select is visible when inverseSelection is true', () => {
  getWrapper({ inverseSelection: true });
  expect(screen.getByText('is not')).toBeInTheDocument();
});

test('Is/Is Not select is not visible when inverseSelection is false', () => {
  getWrapper({ inverseSelection: false });
  expect(screen.queryByText('is not')).not.toBeInTheDocument();
});

test('Is/Is Not select toggles correctly', async () => {
  getWrapper({ inverseSelection: true });

  const isNotSelect = screen.getByText('is not');
  expect(isNotSelect).toBeInTheDocument();

  // Click to open dropdown
  await userEvent.click(isNotSelect);

  // Click "is" option
  await userEvent.click(screen.getByText('is'));

  // Should update excludeFilterValues to false
  expect(setDataMask).toHaveBeenCalledWith(
    expect.objectContaining({
      filterState: expect.objectContaining({
        excludeFilterValues: false,
      }),
    }),
  );
});

test('Should not allow for new values when creatable is false', async () => {
  getWrapper({ creatable: false });
  await userEvent.type(screen.getByRole('combobox'), 'new value');
  expect(screen.queryByTitle('new value')).not.toBeInTheDocument();
});

test('Should allow for new values when creatable is true', async () => {
  getWrapper({ creatable: true });
  await userEvent.type(screen.getByRole('combobox'), 'new value');
  expect(await screen.findByTitle('new value')).toBeInTheDocument();
});

test('preserves backend order when sortMetric is specified', async () => {
  const testData = [
    { gender: 'zebra' },
    { gender: 'alpha' },
    { gender: 'beta' },
  ];

  const testProps = {
    ...selectMultipleProps,
    formData: {
      ...selectMultipleProps.formData,
      sortMetric: 'count',
      sortAscending: true,
    },
    queriesData: [
      {
        rowcount: 3,
        colnames: ['gender'],
        coltypes: [1],
        data: testData,
        applied_filters: [{ column: 'gender' }],
        rejected_filters: [],
      },
    ],
    filterState: {
      value: [],
      label: '',
      excludeFilterValues: true,
    },
  };

  render(
    // @ts-expect-error
    <SelectFilterPlugin
      // @ts-expect-error
      {...transformProps(testProps)}
      setDataMask={jest.fn()}
      showOverflow={false}
    />,
    {
      useRedux: true,
      initialState: {
        nativeFilters: {
          filters: {
            'test-filter': {
              name: 'Test Filter',
            },
          },
        },
        dataMask: {
          'test-filter': {
            extraFormData: {},
            filterState: {
              value: [],
              label: '',
              excludeFilterValues: true,
            },
          },
        },
      },
    },
  );

  const [filterSelect] = screen.getAllByRole('combobox');
  await userEvent.click(filterSelect);

  // When sortMetric is specified, options should appear in the original data order
  // (zebra, alpha, beta) not alphabetically sorted
  const options = screen.getAllByRole('option');
  expect(options[0]).toHaveTextContent('zebra');
  expect(options[1]).toHaveTextContent('alpha');
  expect(options[2]).toHaveTextContent('beta');
});

test('applies alphabetical sorting when sortMetric is not specified', async () => {
  const testData = [
    { gender: 'zebra' },
    { gender: 'alpha' },
    { gender: 'beta' },
  ];

  const testProps = {
    ...selectMultipleProps,
    formData: {
      ...selectMultipleProps.formData,
      sortMetric: undefined,
      sortAscending: true,
    },
    queriesData: [
      {
        rowcount: 3,
        colnames: ['gender'],
        coltypes: [1],
        data: testData,
        applied_filters: [{ column: 'gender' }],
        rejected_filters: [],
      },
    ],
    filterState: {
      value: [],
      label: '',
      excludeFilterValues: true,
    },
  };

  render(
    // @ts-expect-error
    <SelectFilterPlugin
      // @ts-expect-error
      {...transformProps(testProps)}
      setDataMask={jest.fn()}
      showOverflow={false}
    />,
    {
      useRedux: true,
      initialState: {
        nativeFilters: {
          filters: {
            'test-filter': {
              name: 'Test Filter',
            },
          },
        },
        dataMask: {
          'test-filter': {
            extraFormData: {},
            filterState: {
              value: [],
              label: '',
              excludeFilterValues: true,
            },
          },
        },
      },
    },
  );

  const [filterSelect] = screen.getAllByRole('combobox');
  await userEvent.click(filterSelect);

  // When sortMetric is not specified, options should be sorted alphabetically
  // (alpha, beta, zebra)
  const options = screen.getAllByRole('option');
  expect(options[0]).toHaveTextContent('alpha');
  expect(options[1]).toHaveTextContent('beta');
  expect(options[2]).toHaveTextContent('zebra');
});

test('applies descending alphabetical sorting when sortAscending is false and no sortMetric', async () => {
  const testData = [
    { gender: 'zebra' },
    { gender: 'alpha' },
    { gender: 'beta' },
  ];

  const testProps = {
    ...selectMultipleProps,
    formData: {
      ...selectMultipleProps.formData,
      sortMetric: undefined,
      sortAscending: false,
    },
    queriesData: [
      {
        rowcount: 3,
        colnames: ['gender'],
        coltypes: [1],
        data: testData,
        applied_filters: [{ column: 'gender' }],
        rejected_filters: [],
      },
    ],
    filterState: {
      value: [],
      label: '',
      excludeFilterValues: true,
    },
  };

  render(
    // @ts-expect-error
    <SelectFilterPlugin
      // @ts-expect-error
      {...transformProps(testProps)}
      setDataMask={jest.fn()}
      showOverflow={false}
    />,
    {
      useRedux: true,
      initialState: {
        nativeFilters: {
          filters: {
            'test-filter': {
              name: 'Test Filter',
            },
          },
        },
        dataMask: {
          'test-filter': {
            extraFormData: {},
            filterState: {
              value: [],
              label: '',
              excludeFilterValues: true,
            },
          },
        },
      },
    },
  );

  const [filterSelect] = screen.getAllByRole('combobox');
  await userEvent.click(filterSelect);

  // When sortAscending is false and no sortMetric, options should be sorted
  // in descending alphabetical order (zebra, beta, alpha)
  const options = screen.getAllByRole('option');
  expect(options[0]).toHaveTextContent('zebra');
  expect(options[1]).toHaveTextContent('beta');
  expect(options[2]).toHaveTextContent('alpha');
});

test('preserves backend order even when sortAscending is false and sortMetric is specified', async () => {
  const testData = [
    { gender: 'zebra' },
    { gender: 'alpha' },
    { gender: 'beta' },
  ];

  const testProps = {
    ...selectMultipleProps,
    formData: {
      ...selectMultipleProps.formData,
      sortMetric: 'count',
      sortAscending: false,
    },
    queriesData: [
      {
        rowcount: 3,
        colnames: ['gender'],
        coltypes: [1],
        data: testData,
        applied_filters: [{ column: 'gender' }],
        rejected_filters: [],
      },
    ],
    filterState: {
      value: [],
      label: '',
      excludeFilterValues: true,
    },
  };

  render(
    // @ts-expect-error
    <SelectFilterPlugin
      // @ts-expect-error
      {...transformProps(testProps)}
      setDataMask={jest.fn()}
      showOverflow={false}
    />,
    {
      useRedux: true,
      initialState: {
        nativeFilters: {
          filters: {
            'test-filter': {
              name: 'Test Filter',
            },
          },
        },
        dataMask: {
          'test-filter': {
            extraFormData: {},
            filterState: {
              value: [],
              label: '',
              excludeFilterValues: true,
            },
          },
        },
      },
    },
  );

  const [filterSelect] = screen.getAllByRole('combobox');
  await userEvent.click(filterSelect);

  // When sortMetric is specified, original order should be preserved regardless
  // of sortAscending value (zebra, alpha, beta)
  const options = screen.getAllByRole('option');
  expect(options[0]).toHaveTextContent('zebra');
  expect(options[1]).toHaveTextContent('alpha');
  expect(options[2]).toHaveTextContent('beta');
});

test('sorts numeric filter values numerically, not lexicographically, when no sortMetric is specified', async () => {
  // Regression for #36775: numeric filter values were sorted as strings
  // (localeCompare on the formatted label), producing "1, 10, 100, 2"
  // instead of the expected "1, 2, 10, 100".
  const testData = [{ age: 10 }, { age: 2 }, { age: 100 }];

  const testProps = {
    ...selectMultipleProps,
    formData: {
      ...selectMultipleProps.formData,
      groupby: ['age'],
      sortMetric: undefined,
      sortAscending: true,
    },
    queriesData: [
      {
        rowcount: 3,
        colnames: ['age'],
        coltypes: [0],
        data: testData,
        applied_filters: [{ column: 'age' }],
        rejected_filters: [],
      },
    ],
    filterState: {
      value: [],
      label: '',
      excludeFilterValues: true,
    },
  };

  render(
    // @ts-expect-error
    <SelectFilterPlugin
      // @ts-expect-error
      {...transformProps(testProps)}
      setDataMask={jest.fn()}
      showOverflow={false}
    />,
    {
      useRedux: true,
      initialState: {
        nativeFilters: {
          filters: {
            'test-filter': {
              name: 'Test Filter',
            },
          },
        },
        dataMask: {
          'test-filter': {
            extraFormData: {},
            filterState: {
              value: [],
              label: '',
              excludeFilterValues: true,
            },
          },
        },
      },
    },
  );

  const [filterSelect] = screen.getAllByRole('combobox');
  await userEvent.click(filterSelect);

  // Options should appear in ascending numeric order (2, 10, 100), not
  // ascending lexicographic order of their formatted labels (10, 100, 2).
  const options = screen.getAllByRole('option');
  expect(options[0]).toHaveTextContent('2');
  expect(options[1]).toHaveTextContent('10');
  expect(options[2]).toHaveTextContent('100');
});

test('sorts BIGINT filter values numerically when values decode to native bigint', async () => {
  // BIGINT columns with 16+ digit values decode to native `bigint` (see
  // json-bigint parsing of the chart data response), not `number`. Those
  // values must still sort numerically rather than falling back to
  // lexicographic string comparison ("10", "100", "2").
  const testData = [
    { age: 10000000000000000n },
    { age: 2000000000000000n },
    { age: 100000000000000000n },
  ];

  const testProps = {
    ...selectMultipleProps,
    formData: {
      ...selectMultipleProps.formData,
      groupby: ['age'],
      sortMetric: undefined,
      sortAscending: true,
    },
    queriesData: [
      {
        rowcount: 3,
        colnames: ['age'],
        coltypes: [0],
        data: testData,
        applied_filters: [{ column: 'age' }],
        rejected_filters: [],
      },
    ],
    filterState: {
      value: [],
      label: '',
      excludeFilterValues: true,
    },
  };

  render(
    // @ts-expect-error
    <SelectFilterPlugin
      // @ts-expect-error
      {...transformProps(testProps)}
      setDataMask={jest.fn()}
      showOverflow={false}
    />,
    {
      useRedux: true,
      initialState: {
        nativeFilters: {
          filters: {
            'test-filter': {
              name: 'Test Filter',
            },
          },
        },
        dataMask: {
          'test-filter': {
            extraFormData: {},
            filterState: {
              value: [],
              label: '',
              excludeFilterValues: true,
            },
          },
        },
      },
    },
  );

  const [filterSelect] = screen.getAllByRole('combobox');
  await userEvent.click(filterSelect);

  const options = screen.getAllByRole('option');
  expect(options[0]).toHaveTextContent('2000000000000000');
  expect(options[1]).toHaveTextContent('10000000000000000');
  expect(options[2]).toHaveTextContent('100000000000000000');
});

test('shows create option for multi-select creatable filter when typing', async () => {
  getWrapper({ creatable: true, multiSelect: true });
  await userEvent.type(screen.getByRole('combobox'), 'brand-new');
  expect(await screen.findByTitle('brand-new')).toBeInTheDocument();
});

test('says the list is capped when it hits the row limit', async () => {
  // 3 rows of data against a limit of 3: the user is looking at a page, not
  // at every value the column has.
  getWrapper({ rowLimit: 3 });
  await userEvent.click(screen.getAllByRole('combobox')[0]);
  expect(
    await screen.findByText(/Only the first 3 values are listed/),
  ).toBeInTheDocument();
});

test('offers the ways out that the filter actually supports', async () => {
  getWrapper({ rowLimit: 3, creatable: true, searchAllOptions: true });
  await userEvent.click(screen.getAllByRole('combobox')[0]);
  expect(
    await screen.findByText(/Type to search all of them/),
  ).toBeInTheDocument();
  expect(
    screen.getByText(/You can enter a value that is not listed/),
  ).toBeInTheDocument();
});

test('says nothing when the whole column fits under the limit', async () => {
  getWrapper();
  await userEvent.click(screen.getAllByRole('combobox')[0]);
  expect(await screen.findByRole('combobox')).toBeInTheDocument();
  expect(screen.queryByText(/Only the first/)).not.toBeInTheDocument();
});

test('shows create option when searchAllOptions is true', async () => {
  // Server-side search returns a bounded page, so a value that exists in the
  // data can still be missing from the dropdown. Suppressing the create
  // option there leaves the user with no way to apply it at all.
  getWrapper({ creatable: true, searchAllOptions: true });
  await userEvent.type(screen.getByRole('combobox'), 'brand-new');
  expect(await screen.findByTitle('brand-new')).toBeInTheDocument();
});

// The native Value filter's "Select all" targets the whole column, so its
// count must stay pinned to the full option set while the user searches — no
// transient scoped value. This integration
// test uses `creatable: false`, where the plugin does not churn its `options`
// reference on search, so `visibleOptions` stays narrowed and the un-fixed
// code would leave the badge stuck at the scoped count — making the fix
// observable at a settled point. (The default `creatable: true` path self-
// corrects once the options churn fires, so its flicker is transient; the
// count-stability mechanism itself is covered comprehensively by the
// superset-ui-core Select component tests.) The default fixture only has 3
// rows, so this uses a >=4-value column to enable the "Select all" badge.
const STABLE_DATA = [
  { gender: 'apple' },
  { gender: 'apricot' },
  { gender: 'banana' },
  { gender: 'blueberry' },
  { gender: 'cherry' },
];

const renderValueFilter = (
  overrides: Partial<PluginFilterSelectQueryFormData> = {},
) => {
  const setDataMaskMock = jest.fn();
  const testProps = {
    ...selectMultipleProps,
    formData: {
      ...selectMultipleProps.formData,
      multiSelect: true,
      searchAllOptions: false,
      ...overrides,
    },
    queriesData: [
      {
        rowcount: STABLE_DATA.length,
        colnames: ['gender'],
        coltypes: [1],
        data: STABLE_DATA,
        applied_filters: [{ column: 'gender' }],
        rejected_filters: [],
      },
    ],
    filterState: { value: [] },
  };
  render(
    // @ts-expect-error
    <SelectFilterPlugin
      // @ts-expect-error
      {...transformProps(testProps)}
      setDataMask={setDataMaskMock}
      showOverflow={false}
    />,
    {
      useRedux: true,
      initialState: {
        nativeFilters: {
          filters: { 'test-filter': { name: 'Test Filter' } },
        },
        dataMask: {
          'test-filter': {
            extraFormData: {},
            filterState: { value: [] },
          },
        },
      },
    },
  );
  return setDataMaskMock;
};

test('keeps "Select all" pinned to the full column while searching (creatable false)', async () => {
  const setDataMaskMock = renderValueFilter({ creatable: false });
  const [filterSelect] = screen.getAllByRole('combobox');
  await userEvent.click(filterSelect);
  // Baseline: full-column count before searching.
  expect(await screen.findByText('Select all (5)')).toBeInTheDocument();

  await userEvent.type(filterSelect, 'ap');
  act(() => {
    // Advance past both the plugin's SLOW_DEBOUNCE and the Select's
    // FAST_DEBOUNCE so the option list narrows.
    jest.advanceTimersByTime(1000);
  });
  // The search narrows the list (banana drops out)...
  await waitFor(() =>
    expect(
      screen.queryByRole('option', { name: /banana/i }),
    ).not.toBeInTheDocument(),
  );
  // ...but the badge still reports the FULL column count, never the scoped 2.
  expect(screen.getByText('Select all (5)')).toBeInTheDocument();
  expect(screen.queryByText('Select all (2)')).not.toBeInTheDocument();

  // Clicking "Select all" selects the entire column, not the search subset.
  await userEvent.click(screen.getByText('Select all (5)'));
  await waitFor(() => {
    const lastValue =
      setDataMaskMock.mock.calls.at(-1)?.[0]?.filterState?.value;
    expect(lastValue).toHaveLength(STABLE_DATA.length);
  });
});

test('Select boolean FALSE value in single-select mode', async () => {
  jest.useRealTimers();
  const setDataMaskMock = jest.fn();
  const testProps = {
    ...selectMultipleProps,
    formData: {
      ...selectMultipleProps.formData,
      multiSelect: false,
      groupby: ['is_active'],
    },
    queriesData: [
      {
        ...selectMultipleProps.queriesData[0],
        colnames: ['is_active'],
        data: [{ is_active: true }, { is_active: false }],
        applied_filters: [{ column: 'is_active' }],
      },
    ],
    filterState: { value: undefined },
  };

  render(
    // @ts-expect-error
    <SelectFilterPlugin
      // @ts-expect-error
      {...transformProps(testProps)}
      setDataMask={setDataMaskMock}
      showOverflow={false}
    />,
    {
      useRedux: true,
      initialState: {
        nativeFilters: {
          filters: {
            'test-filter': {
              name: 'Test Filter',
            },
          },
        },
        dataMask: {
          'test-filter': {
            extraFormData: {},
            filterState: {
              value: undefined,
            },
          },
        },
      },
    },
  );

  const filterSelect = screen.getByRole('combobox');
  await userEvent.click(filterSelect);

  const falseOption = await screen.findByRole('option', { name: /false/i });
  await userEvent.click(falseOption);

  await waitFor(() => {
    expect(setDataMaskMock).toHaveBeenCalledWith(
      expect.objectContaining({
        extraFormData: {
          filters: [
            {
              col: 'is_active',
              op: 'IN',
              val: [false],
            },
          ],
        },
        filterState: expect.objectContaining({
          value: [false],
        }),
      }),
    );
  });
});

test('Select boolean TRUE value in single-select mode', async () => {
  jest.useRealTimers();
  const setDataMaskMock = jest.fn();
  const testProps = {
    ...selectMultipleProps,
    formData: {
      ...selectMultipleProps.formData,
      multiSelect: false,
      groupby: ['is_active'],
    },
    queriesData: [
      {
        ...selectMultipleProps.queriesData[0],
        colnames: ['is_active'],
        data: [{ is_active: true }, { is_active: false }],
        applied_filters: [{ column: 'is_active' }],
      },
    ],
    filterState: { value: undefined },
  };

  render(
    // @ts-expect-error
    <SelectFilterPlugin
      // @ts-expect-error
      {...transformProps(testProps)}
      setDataMask={setDataMaskMock}
      showOverflow={false}
    />,
    {
      useRedux: true,
      initialState: {
        nativeFilters: {
          filters: {
            'test-filter': {
              name: 'Test Filter',
            },
          },
        },
        dataMask: {
          'test-filter': {
            extraFormData: {},
            filterState: {
              value: undefined,
            },
          },
        },
      },
    },
  );

  const filterSelect = screen.getByRole('combobox');
  await userEvent.click(filterSelect);

  const trueOption = await screen.findByRole('option', { name: /true/i });
  await userEvent.click(trueOption);

  await waitFor(() => {
    expect(setDataMaskMock).toHaveBeenCalledWith(
      expect.objectContaining({
        extraFormData: {
          filters: [
            {
              col: 'is_active',
              op: 'IN',
              val: [true],
            },
          ],
        },
        filterState: expect.objectContaining({
          value: [true],
        }),
      }),
    );
  });
});

test('Select both boolean values in multi-select mode', async () => {
  jest.useRealTimers();
  const setDataMaskMock = jest.fn();
  const testProps = {
    ...selectMultipleProps,
    formData: {
      ...selectMultipleProps.formData,
      multiSelect: true,
      groupby: ['is_active'],
    },
    queriesData: [
      {
        ...selectMultipleProps.queriesData[0],
        colnames: ['is_active'],
        data: [{ is_active: true }, { is_active: false }],
        applied_filters: [{ column: 'is_active' }],
      },
    ],
    filterState: { value: [true] },
  };

  render(
    // @ts-expect-error
    <SelectFilterPlugin
      // @ts-expect-error
      {...transformProps(testProps)}
      setDataMask={setDataMaskMock}
      showOverflow={false}
    />,
    {
      useRedux: true,
      initialState: {
        nativeFilters: {
          filters: {
            'test-filter': {
              name: 'Test Filter',
            },
          },
        },
        dataMask: {
          'test-filter': {
            extraFormData: {},
            filterState: {
              value: [true],
            },
          },
        },
      },
    },
  );

  const filterSelect = screen.getByRole('combobox');
  await userEvent.click(filterSelect);

  const falseOption = await screen.findByRole('option', { name: /false/i });
  await userEvent.click(falseOption);

  await waitFor(() => {
    expect(setDataMaskMock).toHaveBeenCalledWith(
      expect.objectContaining({
        extraFormData: {
          filters: [
            {
              col: 'is_active',
              op: 'IN',
              val: [true, false],
            },
          ],
        },
        filterState: expect.objectContaining({
          value: [true, false],
        }),
      }),
    );
  });
});

test('Select boolean filter with null values', async () => {
  jest.useRealTimers();
  const setDataMaskMock = jest.fn();
  const testProps = {
    ...selectMultipleProps,
    formData: {
      ...selectMultipleProps.formData,
      multiSelect: true,
      groupby: ['is_active'],
    },
    queriesData: [
      {
        ...selectMultipleProps.queriesData[0],
        colnames: ['is_active'],
        data: [{ is_active: true }, { is_active: false }, { is_active: null }],
        applied_filters: [{ column: 'is_active' }],
      },
    ],
    filterState: { value: [false] },
  };

  render(
    // @ts-expect-error
    <SelectFilterPlugin
      // @ts-expect-error
      {...transformProps(testProps)}
      setDataMask={setDataMaskMock}
      showOverflow={false}
    />,
    {
      useRedux: true,
      initialState: {
        nativeFilters: {
          filters: {
            'test-filter': {
              name: 'Test Filter',
            },
          },
        },
        dataMask: {
          'test-filter': {
            extraFormData: {},
            filterState: {
              value: [false],
            },
          },
        },
      },
    },
  );

  const filterSelect = screen.getByRole('combobox');
  await userEvent.click(filterSelect);

  const nullOption = await screen.findByRole('option', { name: NULL_STRING });
  await userEvent.click(nullOption);

  await waitFor(() => {
    expect(setDataMaskMock).toHaveBeenCalledWith(
      expect.objectContaining({
        extraFormData: {
          filters: [
            {
              col: 'is_active',
              op: 'IN',
              val: [false, null],
            },
          ],
        },
        filterState: expect.objectContaining({
          value: [false, null],
        }),
      }),
    );
  });
});

test('Clear boolean FALSE value', async () => {
  jest.useRealTimers();
  const setDataMaskMock = jest.fn();
  const testProps = {
    ...selectMultipleProps,
    formData: {
      ...selectMultipleProps.formData,
      multiSelect: false,
      enableEmptyFilter: false,
      groupby: ['is_active'],
    },
    queriesData: [
      {
        ...selectMultipleProps.queriesData[0],
        colnames: ['is_active'],
        data: [{ is_active: true }, { is_active: false }],
        applied_filters: [{ column: 'is_active' }],
      },
    ],
    filterState: { value: [false] },
  };

  render(
    // @ts-expect-error
    <SelectFilterPlugin
      // @ts-expect-error
      {...transformProps(testProps)}
      setDataMask={setDataMaskMock}
      showOverflow={false}
    />,
    {
      useRedux: true,
      initialState: {
        nativeFilters: {
          filters: {
            'test-filter': {
              name: 'Test Filter',
            },
          },
        },
        dataMask: {
          'test-filter': {
            extraFormData: {},
            filterState: {
              value: [false],
            },
          },
        },
      },
    },
  );

  await userEvent.click(
    screen.getByRole('img', {
      name: /close-circle/i,
      hidden: true,
    }),
  );

  await waitFor(() => {
    expect(setDataMaskMock).toHaveBeenCalledWith({
      extraFormData: {},
      filterState: {
        label: undefined,
        value: null,
        excludeFilterValues: true,
      },
    });
  });
});

test('Clear boolean TRUE value', async () => {
  jest.useRealTimers();
  const setDataMaskMock = jest.fn();
  const testProps = {
    ...selectMultipleProps,
    formData: {
      ...selectMultipleProps.formData,
      multiSelect: false,
      enableEmptyFilter: false,
      groupby: ['is_active'],
    },
    queriesData: [
      {
        ...selectMultipleProps.queriesData[0],
        colnames: ['is_active'],
        data: [{ is_active: true }, { is_active: false }],
        applied_filters: [{ column: 'is_active' }],
      },
    ],
    filterState: { value: [true] },
  };

  render(
    // @ts-expect-error
    <SelectFilterPlugin
      // @ts-expect-error
      {...transformProps(testProps)}
      setDataMask={setDataMaskMock}
      showOverflow={false}
    />,
    {
      useRedux: true,
      initialState: {
        nativeFilters: {
          filters: {
            'test-filter': {
              name: 'Test Filter',
            },
          },
        },
        dataMask: {
          'test-filter': {
            extraFormData: {},
            filterState: {
              value: [true],
            },
          },
        },
      },
    },
  );

  await userEvent.click(
    screen.getByRole('img', {
      name: /close-circle/i,
      hidden: true,
    }),
  );

  await waitFor(() => {
    expect(setDataMaskMock).toHaveBeenCalledWith({
      extraFormData: {},
      filterState: {
        label: undefined,
        value: null,
        excludeFilterValues: true,
      },
    });
  });
});

test('re-selects the first item when the value is reset to undefined', async () => {
  // Re-hydrating the dashboard resets the value to `undefined` while the
  // options stay the same; the first item must be selected again, otherwise
  // a "Select first filter value by default" filter blocks the dashboard.
  const setDataMaskMock = jest.fn();
  const props = buildSelectFilterProps({
    formData: { defaultToFirstItem: true, multiSelect: false },
    filterState: { value: ['girl'] },
    setDataMask: setDataMaskMock,
  });
  const reduxState = {
    useRedux: true,
    initialState: {
      nativeFilters: {
        filters: { 'test-filter': { name: 'Test Filter' } },
      },
    },
  };

  const { rerender } = render(<SelectFilterPlugin {...props} />, reduxState);
  await waitFor(() => {
    expect(setDataMaskMock).toHaveBeenLastCalledWith(
      expect.objectContaining({
        filterState: expect.objectContaining({ value: ['girl'] }),
      }),
    );
  });

  rerender(
    <SelectFilterPlugin {...props} filterState={{ value: undefined }} />,
  );

  await waitFor(() => {
    expect(setDataMaskMock).toHaveBeenLastCalledWith(
      expect.objectContaining({
        filterState: expect.objectContaining({ value: ['boy'] }),
      }),
    );
  });
});

const firstItemReduxState = {
  useRedux: true,
  initialState: {
    nativeFilters: {
      filters: { 'test-filter': { name: 'Test Filter' } },
    },
  },
};

test('publishes the first item again when a value already on the first item is reset to undefined', async () => {
  // The rebuilt mask is identical to the one published before the reset, so
  // it has to be published again for the filter bar to re-apply it.
  const setDataMaskMock = jest.fn();
  const props = buildSelectFilterProps({
    formData: { defaultToFirstItem: true, multiSelect: false },
    filterState: { value: ['boy'] },
    setDataMask: setDataMaskMock,
  });

  const { rerender } = render(
    <SelectFilterPlugin {...props} />,
    firstItemReduxState,
  );
  await waitFor(() => {
    expect(setDataMaskMock).toHaveBeenLastCalledWith(
      expect.objectContaining({
        filterState: expect.objectContaining({ value: ['boy'] }),
      }),
    );
  });
  const callsBeforeReset = setDataMaskMock.mock.calls.length;

  rerender(
    <SelectFilterPlugin {...props} filterState={{ value: undefined }} />,
  );

  await waitFor(() => {
    expect(setDataMaskMock.mock.calls.length).toBeGreaterThan(callsBeforeReset);
  });
  expect(setDataMaskMock).toHaveBeenLastCalledWith(
    expect.objectContaining({
      filterState: expect.objectContaining({ value: ['boy'] }),
    }),
  );
});

test('publishes null again when a filter without options is reset to undefined', async () => {
  const setDataMaskMock = jest.fn();
  const props = {
    ...buildSelectFilterProps({
      formData: { defaultToFirstItem: true, multiSelect: false },
      filterState: { value: undefined },
      setDataMask: setDataMaskMock,
    }),
    data: [],
  };

  const { rerender } = render(
    <SelectFilterPlugin {...props} />,
    firstItemReduxState,
  );
  await waitFor(() => {
    expect(setDataMaskMock).toHaveBeenLastCalledWith(
      expect.objectContaining({
        filterState: expect.objectContaining({ value: null }),
      }),
    );
  });
  // The filter bar hands the settled null back down.
  rerender(<SelectFilterPlugin {...props} filterState={{ value: null }} />);
  const callsBeforeReset = setDataMaskMock.mock.calls.length;

  rerender(
    <SelectFilterPlugin {...props} filterState={{ value: undefined }} />,
  );

  await waitFor(() => {
    expect(setDataMaskMock.mock.calls.length).toBeGreaterThan(callsBeforeReset);
  });
  expect(setDataMaskMock).toHaveBeenLastCalledWith(
    expect.objectContaining({
      filterState: expect.objectContaining({ value: null }),
    }),
  );
});

test('re-selects the first item after a user clear when the value is reset to undefined', async () => {
  // Resetting the value to "never set" discards a clear the user had not
  // applied, so it must not keep the first item from being selected again.
  const setDataMaskMock = jest.fn();
  const props = buildSelectFilterProps({
    // A "Select first filter value by default" filter has no default value;
    // the fixture's default value would otherwise mask the bug.
    formData: {
      defaultToFirstItem: true,
      multiSelect: false,
      defaultValue: undefined,
    },
    filterState: { value: ['boy'] },
    setDataMask: setDataMaskMock,
  });

  const { rerender } = render(
    <SelectFilterPlugin {...props} />,
    firstItemReduxState,
  );
  await userEvent.click(
    screen.getByRole('img', { name: /close-circle/i, hidden: true }),
  );
  expect(setDataMaskMock).toHaveBeenLastCalledWith(
    expect.objectContaining({
      filterState: expect.objectContaining({ value: null }),
    }),
  );
  // The filter bar hands the user's clear back down.
  rerender(<SelectFilterPlugin {...props} filterState={{ value: null }} />);

  rerender(
    <SelectFilterPlugin {...props} filterState={{ value: undefined }} />,
  );

  await waitFor(() => {
    expect(setDataMaskMock).toHaveBeenLastCalledWith(
      expect.objectContaining({
        filterState: expect.objectContaining({ value: ['boy'] }),
      }),
    );
  });
});

test('preserves dependent filter value restored from URL when it exists in data', async () => {
  const setDataMaskMock = jest.fn();
  const testProps = {
    ...selectMultipleProps,
    formData: {
      ...selectMultipleProps.formData,
      defaultToFirstItem: true,
      multiSelect: false,
      // Non-empty extraFormData indicates parent filter dependency
      extraFormData: {
        filters: [{ col: 'region', op: 'IN', val: ['North America'] }],
      },
    },
    // 'girl' is NOT the first item but exists in data — simulates a
    // value restored from URL/permalink for a dependent filter
    filterState: { value: ['girl'] },
  };

  render(
    // @ts-expect-error
    <SelectFilterPlugin
      // @ts-expect-error
      {...transformProps(testProps)}
      setDataMask={setDataMaskMock}
      showOverflow={false}
    />,
    {
      useRedux: true,
      initialState: {
        nativeFilters: {
          filters: {
            'test-filter': {
              name: 'Test Filter',
            },
          },
        },
        dataMask: {
          'test-filter': {
            extraFormData: {},
            filterState: {
              value: ['girl'],
            },
          },
        },
      },
    },
  );

  await waitFor(() => {
    expect(setDataMaskMock).toHaveBeenLastCalledWith(
      expect.objectContaining({
        filterState: expect.objectContaining({
          value: ['girl'],
        }),
      }),
    );
  });
});

test('keeps a dependent filter empty after the user clears it', async () => {
  // Regression: a dependent filter with "Select first filter value by default"
  // used to re-apply the first option as soon as the cleared value round-tripped
  // through the filter bar, making it impossible to clear.
  jest.useRealTimers();
  const setDataMaskMock = jest.fn();
  const testProps = {
    ...selectMultipleProps,
    formData: {
      ...selectMultipleProps.formData,
      multiSelect: false,
      enableEmptyFilter: false,
      defaultToFirstItem: true,
      // Non-empty extraFormData is what marks this filter as dependent
      extraFormData: {
        filters: [{ col: 'region', op: 'IN', val: ['North America'] }],
      },
    },
  };

  // The filter bar feeds every dispatched dataMask back into the plugin as the
  // controlled `filterState` prop; the harness reproduces that round-trip.
  const ControlledSelectFilter = () => {
    const [filterState, setFilterState] = useState<FilterState>({
      value: ['boy'],
    });
    const handleDataMask = useCallback((dataMask: DataMask) => {
      setDataMaskMock(dataMask);
      setFilterState(prev => ({ ...prev, ...dataMask.filterState }));
    }, []);
    return (
      // @ts-expect-error
      <SelectFilterPlugin
        // @ts-expect-error
        {...transformProps({ ...testProps, filterState })}
        setDataMask={handleDataMask}
        showOverflow={false}
      />
    );
  };

  render(<ControlledSelectFilter />, {
    useRedux: true,
    initialState: {
      nativeFilters: {
        filters: {
          'test-filter': {
            name: 'Test Filter',
          },
        },
      },
      dataMask: {
        'test-filter': {
          extraFormData: {},
          filterState: { value: ['boy'] },
        },
      },
    },
  });

  await userEvent.click(
    screen.getByRole('img', {
      name: /close-circle/i,
      hidden: true,
    }),
  );

  await waitFor(() =>
    expect(setDataMaskMock).toHaveBeenLastCalledWith(
      expect.objectContaining({
        extraFormData: {},
        filterState: expect.objectContaining({ value: null }),
      }),
    ),
  );

  // Let the re-validation effects settle: the value must not come back
  await act(async () => {
    await Promise.resolve();
  });
  expect(setDataMaskMock).toHaveBeenLastCalledWith(
    expect.objectContaining({
      filterState: expect.objectContaining({ value: null }),
    }),
  );
  expect(screen.queryByTitle('boy')).not.toBeInTheDocument();
});

test('keeps a dependent filter empty when it mounts with a cleared value', async () => {
  // Regression: after a reload the cleared state comes back as `value: null` on
  // a fresh component, so the in-memory "user cleared this" ref is gone. The
  // first item must still not be re-applied.
  const setDataMaskMock = jest.fn();
  const testProps = {
    ...selectMultipleProps,
    formData: {
      ...selectMultipleProps.formData,
      multiSelect: false,
      enableEmptyFilter: false,
      defaultToFirstItem: true,
      extraFormData: {
        filters: [{ col: 'region', op: 'IN', val: ['North America'] }],
      },
    },
    filterState: { value: null },
  };

  render(
    // @ts-expect-error
    <SelectFilterPlugin
      // @ts-expect-error
      {...transformProps(testProps)}
      setDataMask={setDataMaskMock}
      showOverflow={false}
    />,
    {
      useRedux: true,
      initialState: {
        nativeFilters: {
          filters: {
            'test-filter': {
              name: 'Test Filter',
            },
          },
        },
        dataMask: {
          'test-filter': {
            extraFormData: {},
            filterState: { value: null },
          },
        },
      },
    },
  );

  // Let the re-validation effect run before asserting it did nothing
  await act(async () => {
    await Promise.resolve();
  });
  expect(setDataMaskMock).toHaveBeenCalled();
  expect(setDataMaskMock).not.toHaveBeenCalledWith(
    expect.objectContaining({
      filterState: expect.objectContaining({ value: ['boy'] }),
    }),
  );
});

test('resets dependent filter to first item when value does not exist in data', async () => {
  const setDataMaskMock = jest.fn();
  const testProps = {
    ...selectMultipleProps,
    formData: {
      ...selectMultipleProps.formData,
      defaultToFirstItem: true,
      multiSelect: false,
      extraFormData: {
        filters: [{ col: 'region', op: 'IN', val: ['North America'] }],
      },
    },
    // 'unknown' does NOT exist in data — simulates a stale value after
    // parent filter changed to a different selection
    filterState: { value: ['unknown'] },
  };

  render(
    // @ts-expect-error
    <SelectFilterPlugin
      // @ts-expect-error
      {...transformProps(testProps)}
      setDataMask={setDataMaskMock}
      showOverflow={false}
    />,
    {
      useRedux: true,
      initialState: {
        nativeFilters: {
          filters: {
            'test-filter': {
              name: 'Test Filter',
            },
          },
        },
        dataMask: {
          'test-filter': {
            extraFormData: {},
            filterState: {
              value: ['unknown'],
            },
          },
        },
      },
    },
  );

  await waitFor(() => {
    expect(setDataMaskMock).toHaveBeenLastCalledWith(
      expect.objectContaining({
        filterState: expect.objectContaining({
          // Should reset to first item ('boy') since 'unknown' is not in data
          value: ['boy'],
        }),
      }),
    );
  });
});

test('renders text input instead of dropdown when operatorType is ILIKE contains', () => {
  jest.useFakeTimers({ advanceTimers: true });
  const setDataMaskMock = jest.fn();
  const props = buildSelectFilterProps({
    formData: { operatorType: SelectFilterOperatorType.Contains },
    filterState: { value: undefined },
    setDataMask: setDataMaskMock,
  });

  render(<SelectFilterPlugin {...props} />, {
    useRedux: true,
    initialState: {
      nativeFilters: {
        filters: { 'test-filter': { name: 'Test Filter' } },
      },
      dataMask: {
        'test-filter': {
          extraFormData: {},
          filterState: { value: undefined },
        },
      },
    },
  });

  expect(screen.queryByRole('combobox')).not.toBeInTheDocument();
  expect(
    screen.getByPlaceholderText('Type to search (contains)...'),
  ).toBeInTheDocument();
});

test('renders text input with starts-with placeholder', () => {
  jest.useFakeTimers({ advanceTimers: true });
  const setDataMaskMock = jest.fn();
  const props = buildSelectFilterProps({
    formData: { operatorType: SelectFilterOperatorType.StartsWith },
    filterState: { value: undefined },
    setDataMask: setDataMaskMock,
  });

  render(<SelectFilterPlugin {...props} />, {
    useRedux: true,
    initialState: {
      nativeFilters: {
        filters: { 'test-filter': { name: 'Test Filter' } },
      },
      dataMask: {
        'test-filter': {
          extraFormData: {},
          filterState: { value: undefined },
        },
      },
    },
  });

  expect(
    screen.getByPlaceholderText('Type to search (starts with)...'),
  ).toBeInTheDocument();
});

test('typing in LIKE input calls setDataMask with ILIKE Contains payload', async () => {
  jest.useFakeTimers({ advanceTimers: true });
  const setDataMaskMock = jest.fn();
  const props = buildSelectFilterProps({
    formData: { operatorType: SelectFilterOperatorType.Contains },
    filterState: { value: undefined },
    setDataMask: setDataMaskMock,
  });

  render(<SelectFilterPlugin {...props} />, {
    useRedux: true,
    initialState: {
      nativeFilters: {
        filters: { 'test-filter': { name: 'Test Filter' } },
      },
      dataMask: {
        'test-filter': {
          extraFormData: {},
          filterState: { value: undefined },
        },
      },
    },
  });

  setDataMaskMock.mockClear();
  const input = screen.getByPlaceholderText('Type to search (contains)...');
  fireEvent.change(input, { target: { value: 'Jen' } });
  act(() => {
    jest.advanceTimersByTime(500);
  });

  expect(setDataMaskMock).toHaveBeenCalledWith(
    expect.objectContaining({
      extraFormData: {
        filters: [
          {
            col: 'gender',
            op: 'ILIKE',
            val: '%Jen%',
          },
        ],
      },
    }),
  );
});

test('typing in LIKE input with inverse selection calls setDataMask with NOT ILIKE payload', async () => {
  jest.useFakeTimers({ advanceTimers: true });
  const setDataMaskMock = jest.fn();
  const props = buildSelectFilterProps({
    formData: {
      operatorType: SelectFilterOperatorType.Contains,
      inverseSelection: true,
    },
    filterState: { value: undefined },
    setDataMask: setDataMaskMock,
  });

  render(<SelectFilterPlugin {...props} />, {
    useRedux: true,
    initialState: {
      nativeFilters: {
        filters: { 'test-filter': { name: 'Test Filter' } },
      },
      dataMask: {
        'test-filter': {
          extraFormData: {},
          filterState: { value: undefined },
        },
      },
    },
  });

  setDataMaskMock.mockClear();
  const input = screen.getByPlaceholderText('Type to search (contains)...');
  fireEvent.change(input, { target: { value: 'Jen' } });
  act(() => {
    jest.advanceTimersByTime(500);
  });

  expect(setDataMaskMock).toHaveBeenCalledWith(
    expect.objectContaining({
      extraFormData: {
        filters: [
          {
            col: 'gender',
            op: 'NOT ILIKE',
            val: '%Jen%',
          },
        ],
      },
    }),
  );
});

test('clear-all resets LIKE input value and calls setDataMask with empty state', async () => {
  jest.useFakeTimers({ advanceTimers: true });
  const setDataMaskMock = jest.fn();
  const likeProps = buildSelectFilterProps({
    formData: { operatorType: SelectFilterOperatorType.Contains },
    filterState: { value: ['Jen'] },
    setDataMask: setDataMaskMock,
  });

  const reduxState = {
    useRedux: true,
    initialState: {
      nativeFilters: {
        filters: { 'test-filter': { name: 'Test Filter' } },
      },
      dataMask: {
        'test-filter': {
          extraFormData: {
            filters: [{ col: 'gender', op: 'ILIKE', val: '%Jen%' }],
          },
          filterState: { value: ['Jen'] },
        },
      },
    },
  };

  const { rerender } = render(
    <SelectFilterPlugin {...likeProps} />,
    reduxState,
  );

  const input = screen.getByPlaceholderText('Type to search (contains)...');
  expect(input).toHaveValue('Jen');

  setDataMaskMock.mockClear();

  rerender(
    <SelectFilterPlugin
      {...likeProps}
      clearAllTrigger={{ 'test-filter': true }}
    />,
  );

  await waitFor(() => {
    expect(input).toHaveValue('');
  });

  await waitFor(() => {
    expect(setDataMaskMock).toHaveBeenCalledWith(
      expect.objectContaining({
        filterState: expect.objectContaining({
          value: null,
        }),
      }),
    );
  });

  const callsBeforeDebounceFlush = setDataMaskMock.mock.calls.length;

  act(() => {
    jest.advanceTimersByTime(500);
  });

  expect(setDataMaskMock).toHaveBeenCalledTimes(callsBeforeDebounceFlush);
});

test('cascade clear cancels a pending LIKE debounce so stale text is not re-applied', async () => {
  jest.useFakeTimers({ advanceTimers: true });
  const setDataMaskMock = jest.fn();
  const likeProps = buildSelectFilterProps({
    // No configured default, so the cascade clear settles on an empty value
    // instead of re-seeding one.
    formData: {
      operatorType: SelectFilterOperatorType.Contains,
      defaultValue: null,
    },
    filterState: { value: ['Jen'] },
    setDataMask: setDataMaskMock,
  });

  const reduxState = {
    useRedux: true,
    initialState: {
      nativeFilters: {
        filters: { 'test-filter': { name: 'Test Filter' } },
      },
      dataMask: {
        'test-filter': {
          extraFormData: {
            filters: [{ col: 'gender', op: 'ILIKE', val: '%Jen%' }],
          },
          filterState: { value: ['Jen'] },
        },
      },
    },
  };

  const { rerender } = render(
    <SelectFilterPlugin {...likeProps} />,
    reduxState,
  );

  const input = screen.getByPlaceholderText('Type to search (contains)...');

  // Type new text; the LIKE debounce is scheduled but not flushed yet.
  fireEvent.change(input, {
    target: { value: 'Mar' },
  });
  expect(input).toHaveValue('Mar');

  setDataMaskMock.mockClear();

  // A parent filter change cascades a clear into this dependent filter while
  // the LIKE debounce is still pending.
  rerender(
    <SelectFilterPlugin
      {...likeProps}
      filterState={{ value: undefined }}
      cascadeReinitPending={1}
      cascadeReinitTrigger={1}
    />,
  );

  await waitFor(() => {
    expect(input).toHaveValue('');
  });

  await waitFor(() => {
    expect(setDataMaskMock).toHaveBeenCalledWith(
      expect.objectContaining({
        filterState: expect.objectContaining({
          value: null,
        }),
      }),
    );
  });

  const callsBeforeDebounceFlush = setDataMaskMock.mock.calls.length;

  // Without the cancellation fix the pending 'Mar' debounce fires now and
  // re-applies the stale ILIKE %Mar% clause.
  act(() => {
    jest.advanceTimersByTime(500);
  });

  expect(setDataMaskMock).toHaveBeenCalledTimes(callsBeforeDebounceFlush);
});

test('cascade clear re-seeds a defaultToFirstItem filter from the re-scoped options, not the stale ones', async () => {
  const setDataMaskMock = jest.fn();
  const props = buildSelectFilterProps({
    formData: { defaultToFirstItem: true, multiSelect: false },
    filterState: { value: ['boy'] },
    setDataMask: setDataMaskMock,
  });
  const reduxState = {
    useRedux: true,
    initialState: {
      nativeFilters: {
        filters: { 'test-filter': { name: 'Test Filter' } },
      },
      dataMask: {
        'test-filter': {
          extraFormData: {
            filters: [{ col: 'gender', op: 'IN', val: ['boy'] }],
          },
          filterState: { value: ['boy'] },
        },
      },
    },
  };

  const { rerender } = render(<SelectFilterPlugin {...props} />, reduxState);
  setDataMaskMock.mockClear();

  // The parent changed: the cascade stages an undefined value and clears this
  // filter. The options on hand still belong to the old parent selection.
  const clearedProps = { ...props, filterState: { value: undefined } };
  rerender(<SelectFilterPlugin {...clearedProps} cascadeReinitTrigger={1} />);
  await act(async () => {});

  // The filter bar consumes the trigger and starts loading the re-scoped
  // options, handing down fresh form data alongside the stale options.
  rerender(
    <SelectFilterPlugin
      {...clearedProps}
      formData={{ ...props.formData, groupby: ['gender'] }}
      isRefreshing
    />,
  );
  await act(async () => {});

  expect(setDataMaskMock).not.toHaveBeenCalledWith(
    expect.objectContaining({
      filterState: expect.objectContaining({ value: ['boy'] }),
    }),
  );

  // The re-scoped options arrive: the first of them is picked.
  rerender(
    <SelectFilterPlugin
      {...clearedProps}
      formData={{ ...props.formData, groupby: ['gender'] }}
      isRefreshing={false}
      data={[{ gender: 'girl' }, { gender: 'boy' }]}
    />,
  );

  await waitFor(() => {
    expect(setDataMaskMock).toHaveBeenLastCalledWith(
      expect.objectContaining({
        filterState: expect.objectContaining({ value: ['girl'] }),
      }),
    );
  });
});

test('cascade clear settles a defaultToFirstItem filter on null when the re-scoped options are empty', async () => {
  const setDataMaskMock = jest.fn();
  const props = buildSelectFilterProps({
    formData: { defaultToFirstItem: true, multiSelect: false },
    filterState: { value: ['boy'] },
    setDataMask: setDataMaskMock,
  });
  const reduxState = {
    useRedux: true,
    initialState: {
      nativeFilters: {
        filters: { 'test-filter': { name: 'Test Filter' } },
      },
      dataMask: {
        'test-filter': {
          extraFormData: {
            filters: [{ col: 'gender', op: 'IN', val: ['boy'] }],
          },
          filterState: { value: ['boy'] },
        },
      },
    },
  };

  const { rerender } = render(<SelectFilterPlugin {...props} />, reduxState);
  setDataMaskMock.mockClear();

  const clearedProps = { ...props, filterState: { value: undefined } };
  rerender(<SelectFilterPlugin {...clearedProps} cascadeReinitTrigger={1} />);
  await act(async () => {});

  rerender(
    <SelectFilterPlugin
      {...clearedProps}
      formData={{ ...props.formData, groupby: ['gender'] }}
      isRefreshing
    />,
  );
  await act(async () => {});

  // The new parent selection has no rows for this filter: it must not stay
  // pending (undefined), which would block the dashboard behind the
  // required-first gate.
  rerender(
    <SelectFilterPlugin
      {...clearedProps}
      formData={{ ...props.formData, groupby: ['gender'] }}
      isRefreshing={false}
      data={[]}
    />,
  );

  await waitFor(() => {
    expect(setDataMaskMock).toHaveBeenLastCalledWith(
      expect.objectContaining({
        filterState: expect.objectContaining({ value: null }),
      }),
    );
  });
});

const cascadeDefaultProps = (setDataMaskMock: jest.Mock) =>
  buildSelectFilterProps({
    formData: { multiSelect: false, defaultValue: ['girl'] },
    filterState: { value: ['boy'] },
    setDataMask: setDataMaskMock,
  });

const cascadeDefaultReduxState = {
  useRedux: true,
  initialState: {
    nativeFilters: {
      filters: { 'test-filter': { name: 'Test Filter' } },
    },
    dataMask: {
      'test-filter': {
        extraFormData: {
          filters: [{ col: 'gender', op: 'IN', val: ['boy'] }],
        },
        filterState: { value: ['boy'] },
      },
    },
  },
};

// A parent change re-initializes this filter. The filter bar stages an
// undefined value and holds the latch; FilterValue only hands the latch to the
// plugin once the options it holds are the ones the parent's new value scopes,
// so the latch and those options arrive together.
const reinitialize = (
  props: ReturnType<typeof cascadeDefaultProps>,
  data: Record<string, string>[],
) => (
  <SelectFilterPlugin
    {...props}
    filterState={{ value: undefined }}
    formData={{ ...props.formData, groupby: ['gender'] }}
    data={data}
    cascadeReinitTrigger={1}
  />
);

test('re-initialization restores a configured default that the re-scoped options still offer', async () => {
  const setDataMaskMock = jest.fn();
  const props = cascadeDefaultProps(setDataMaskMock);

  const { rerender } = render(
    <SelectFilterPlugin {...props} />,
    cascadeDefaultReduxState,
  );
  setDataMaskMock.mockClear();

  rerender(reinitialize(props, [{ gender: 'girl' }, { gender: 'other' }]));

  await waitFor(() => {
    expect(setDataMaskMock).toHaveBeenLastCalledWith(
      expect.objectContaining({
        filterState: expect.objectContaining({ value: ['girl'] }),
      }),
    );
  });
});

test('re-initialization settles on null when the re-scoped options no longer offer the configured default', async () => {
  const setDataMaskMock = jest.fn();
  const props = cascadeDefaultProps(setDataMaskMock);

  const { rerender } = render(
    <SelectFilterPlugin {...props} />,
    cascadeDefaultReduxState,
  );
  setDataMaskMock.mockClear();

  // The new parent selection excludes the default, so the filter settles on an
  // explicit empty value rather than re-applying a value it cannot offer.
  rerender(reinitialize(props, [{ gender: 'other' }]));

  await waitFor(() => {
    expect(setDataMaskMock).toHaveBeenLastCalledWith(
      expect.objectContaining({
        filterState: expect.objectContaining({ value: null }),
      }),
    );
  });

  // And it stays empty once the latch is dropped: the init effect must not
  // re-apply the default the re-initialization just turned down.
  rerender(
    <SelectFilterPlugin
      {...props}
      filterState={{ value: null }}
      formData={{ ...props.formData, groupby: ['gender'] }}
      data={[{ gender: 'other' }]}
    />,
  );
  await act(async () => {});
  expect(setDataMaskMock).not.toHaveBeenCalledWith(
    expect.objectContaining({
      filterState: expect.objectContaining({ value: ['girl'] }),
    }),
  );
});

test('re-initialization leaves a value settled while the options were loading alone', async () => {
  // The user can still use the control while its options refetch. A pick (or a
  // clear-all) made in that window is the answer, not the default.
  const setDataMaskMock = jest.fn();
  const props = cascadeDefaultProps(setDataMaskMock);

  const { rerender } = render(
    <SelectFilterPlugin {...props} />,
    cascadeDefaultReduxState,
  );
  setDataMaskMock.mockClear();

  rerender(
    <SelectFilterPlugin
      {...props}
      filterState={{ value: ['other'] }}
      formData={{ ...props.formData, groupby: ['gender'] }}
      data={[{ gender: 'girl' }, { gender: 'other' }]}
      cascadeReinitTrigger={1}
    />,
  );
  await act(async () => {});

  expect(setDataMaskMock).not.toHaveBeenCalledWith(
    expect.objectContaining({
      filterState: expect.objectContaining({ value: ['girl'] }),
    }),
  );
});

const clearTheSelect = async () => {
  const clear = document.querySelector('.ant-select-clear') as HTMLElement;
  expect(clear).not.toBeNull();
  await act(async () => {
    await userEvent.click(clear);
  });
};

test('re-initialization honours a clear the user made while the options were loading', async () => {
  // Clearing is an answer, like picking. The value it leaves behind looks like
  // the empty one the cascade staged, so the two are told apart by the filter
  // having been asked to clear rather than by what it now holds.
  const setDataMaskMock = jest.fn();
  const props = cascadeDefaultProps(setDataMaskMock);

  const { rerender } = render(
    <SelectFilterPlugin {...props} />,
    cascadeDefaultReduxState,
  );

  // The round starts: the cascade empties the control, and its options are
  // still loading.
  rerender(
    <SelectFilterPlugin
      {...props}
      filterState={{ value: null }}
      cascadeReinitPending={1}
    />,
  );

  // In that window the user picks a value and then clears it again, which is
  // the only way to reach a cleared control the cascade did not empty itself.
  const [combobox] = screen.getAllByRole('combobox');
  await act(async () => {
    await userEvent.click(combobox);
  });
  await act(async () => {
    await userEvent.click(await screen.findByTitle('boy'));
  });
  await clearTheSelect();
  setDataMaskMock.mockClear();

  // The re-scoped options arrive and do offer the default.
  rerender(
    <SelectFilterPlugin
      {...props}
      filterState={{ value: null }}
      formData={{ ...props.formData, groupby: ['gender'] }}
      data={[{ gender: 'girl' }, { gender: 'other' }]}
      cascadeReinitPending={1}
      cascadeReinitTrigger={1}
    />,
  );
  await act(async () => {});

  expect(setDataMaskMock).not.toHaveBeenCalledWith(
    expect.objectContaining({
      filterState: expect.objectContaining({ value: ['girl'] }),
    }),
  );
});

test('re-initialization overrides a clear the user made before the round started', async () => {
  // A clear from an earlier scope says nothing about this one, so the default
  // still comes back.
  const setDataMaskMock = jest.fn();
  const props = cascadeDefaultProps(setDataMaskMock);

  const { rerender } = render(
    <SelectFilterPlugin {...props} />,
    cascadeDefaultReduxState,
  );

  await clearTheSelect();
  setDataMaskMock.mockClear();

  // Only now does the parent change, and its options arrive offering the
  // default.
  rerender(
    <SelectFilterPlugin
      {...props}
      filterState={{ value: null }}
      formData={{ ...props.formData, groupby: ['gender'] }}
      data={[{ gender: 'girl' }, { gender: 'other' }]}
      cascadeReinitPending={1}
      cascadeReinitTrigger={1}
    />,
  );

  await waitFor(() => {
    expect(setDataMaskMock).toHaveBeenCalledWith(
      expect.objectContaining({
        filterState: expect.objectContaining({ value: ['girl'] }),
      }),
    );
  });
});

test('re-initialization reports back so the filter bar can drop the latch', async () => {
  const setDataMaskMock = jest.fn();
  const onCascadeReinitComplete = jest.fn();
  const props = cascadeDefaultProps(setDataMaskMock);

  const { rerender } = render(
    <SelectFilterPlugin {...props} />,
    cascadeDefaultReduxState,
  );
  rerender(
    <SelectFilterPlugin
      {...props}
      filterState={{ value: undefined }}
      formData={{ ...props.formData, groupby: ['gender'] }}
      data={[{ gender: 'girl' }]}
      cascadeReinitTrigger={1}
      onCascadeReinitComplete={onCascadeReinitComplete}
    />,
  );

  await waitFor(() => {
    expect(onCascadeReinitComplete).toHaveBeenCalledWith('test-filter');
  });
});

test('cascade clear publishes an empty server search after a settled search', async () => {
  jest.useFakeTimers({ advanceTimers: true });
  const setDataMaskMock = jest.fn();
  const props = buildSelectFilterProps({
    // No configured default, so the cascade clear settles on an empty value
    // instead of re-seeding one.
    formData: {
      searchAllOptions: true,
      multiSelect: true,
      defaultValue: null,
    },
    filterState: { value: ['boy'] },
    setDataMask: setDataMaskMock,
  });

  const { rerender } = render(<SelectFilterPlugin {...props} />, {
    useRedux: true,
    initialState: {
      nativeFilters: {
        filters: { 'test-filter': { name: 'Test Filter' } },
      },
      dataMask: {
        'test-filter': { extraFormData: {}, filterState: { value: undefined } },
      },
    },
  });
  const [combobox] = screen.getAllByRole('combobox');
  await userEvent.click(combobox);
  await userEvent.type(combobox, 'ab');
  act(() => {
    jest.advanceTimersByTime(1000);
  });
  await waitFor(() => {
    const lastCall = setDataMaskMock.mock.calls.at(-1)?.[0];
    expect(lastCall?.ownState?.search).toBe('ab');
  });

  // A parent filter change cascades a clear into this dependent filter: the
  // stale server-side search term must not keep scoping the refetched options.
  rerender(
    <SelectFilterPlugin
      {...props}
      filterState={{ value: undefined }}
      cascadeReinitPending={1}
      cascadeReinitTrigger={1}
    />,
  );
  await act(async () => {});
  act(() => {
    jest.advanceTimersByTime(1000);
  });

  const lastCall = setDataMaskMock.mock.calls.at(-1)?.[0];
  expect(lastCall?.ownState?.search).toBe('');
  expect(lastCall?.filterState?.value).toBeNull();
});

test('cascade clear cancels a pending search-all debounce', async () => {
  jest.useFakeTimers({ advanceTimers: true });
  const setDataMaskMock = jest.fn();
  const props = buildSelectFilterProps({
    formData: { searchAllOptions: true, multiSelect: true },
    filterState: { value: ['boy'] },
    setDataMask: setDataMaskMock,
  });

  const { rerender } = render(<SelectFilterPlugin {...props} />, {
    useRedux: true,
    initialState: {
      nativeFilters: {
        filters: { 'test-filter': { name: 'Test Filter' } },
      },
      dataMask: {
        'test-filter': { extraFormData: {}, filterState: { value: undefined } },
      },
    },
  });
  const [combobox] = screen.getAllByRole('combobox');
  await userEvent.click(combobox);
  // Typed but not yet settled: the server search is still pending.
  await userEvent.type(combobox, 'ab');

  rerender(
    <SelectFilterPlugin
      {...props}
      filterState={{ value: undefined }}
      cascadeReinitPending={1}
      cascadeReinitTrigger={1}
    />,
  );
  await act(async () => {});
  act(() => {
    jest.advanceTimersByTime(1000);
  });
  await act(async () => {});

  expect(setDataMaskMock).not.toHaveBeenCalledWith(
    expect.objectContaining({
      ownState: expect.objectContaining({ search: 'ab' }),
    }),
  );
});

test('clear all on a plain filter only clears the value without re-emitting ownState', async () => {
  const setDataMaskMock = jest.fn();
  const props = buildSelectFilterProps({
    formData: { searchAllOptions: false },
    filterState: { value: ['Jen'] },
    setDataMask: setDataMaskMock,
  });

  const reduxState = {
    useRedux: true,
    initialState: {
      nativeFilters: {
        filters: { 'test-filter': { name: 'Test Filter' } },
      },
      dataMask: {
        'test-filter': {
          extraFormData: {
            filters: [{ col: 'gender', op: 'IN', val: ['Jen'] }],
          },
          filterState: { value: ['Jen'] },
        },
      },
    },
  };

  const { rerender } = render(<SelectFilterPlugin {...props} />, reduxState);

  setDataMaskMock.mockClear();

  // A global clear-all signals this filter to reset its selection. Because the
  // filter is not a search-all, it has no server-side search term to wipe.
  // Re-emitting ownState here would drift FilterValue's formData and reload the
  // option list at staging time (before Apply is clicked).
  rerender(
    <SelectFilterPlugin {...props} clearAllTrigger={{ 'test-filter': true }} />,
  );

  await waitFor(() => {
    expect(setDataMaskMock).toHaveBeenCalledWith(
      expect.objectContaining({
        filterState: expect.objectContaining({
          value: null,
        }),
      }),
    );
  });

  expect(setDataMaskMock).not.toHaveBeenCalledWith(
    expect.objectContaining({
      ownState: expect.anything(),
    }),
  );
});

test('pending LIKE debounce still applies after rerender recreates updateDataMask', async () => {
  jest.useFakeTimers({ advanceTimers: true });
  const setDataMaskMock = jest.fn();
  const likeProps = buildSelectFilterProps({
    formData: { operatorType: SelectFilterOperatorType.Contains },
    filterState: { value: undefined },
    setDataMask: setDataMaskMock,
  });

  const reduxState = {
    useRedux: true,
    initialState: {
      nativeFilters: {
        filters: { 'test-filter': { name: 'Test Filter' } },
      },
      dataMask: {
        'test-filter': {
          extraFormData: {},
          filterState: { value: undefined },
        },
      },
    },
  };

  const { rerender } = render(
    <SelectFilterPlugin {...likeProps} />,
    reduxState,
  );

  const input = screen.getByPlaceholderText('Type to search (contains)...');

  // Batch the keystroke and the rerender into one update so the deferred
  // value hasn't settled yet when updateDataMask's identity changes --
  // useDeferredValue has no fixed delay, so letting the keystroke flush on
  // its own (as a real fixed-delay debounce would still be pending) would
  // settle it before the rerender and not exercise the stale-ref path.
  act(() => {
    fireEvent.change(input, { target: { value: 'Jen' } });
    rerender(
      <SelectFilterPlugin
        {...buildSelectFilterProps({
          formData: { operatorType: SelectFilterOperatorType.Contains },
          filterState: { value: undefined, label: 'external change' },
          setDataMask: setDataMaskMock,
        })}
      />,
    );
  });

  await waitFor(() => {
    expect(setDataMaskMock).toHaveBeenCalledWith(
      expect.objectContaining({
        extraFormData: {
          filters: [
            {
              col: 'gender',
              op: 'ILIKE',
              val: '%Jen%',
            },
          ],
        },
      }),
    );
  });
});

test('pending LIKE debounce is canceled when operatorType switches back to Exact', async () => {
  jest.useFakeTimers({ advanceTimers: true });
  const setDataMaskMock = jest.fn();
  const likeProps = buildSelectFilterProps({
    formData: { operatorType: SelectFilterOperatorType.Contains },
    filterState: { value: undefined },
    setDataMask: setDataMaskMock,
  });

  const reduxState = {
    useRedux: true,
    initialState: {
      nativeFilters: {
        filters: { 'test-filter': { name: 'Test Filter' } },
      },
      dataMask: {
        'test-filter': {
          extraFormData: {},
          filterState: { value: undefined },
        },
      },
    },
  };

  const { rerender } = render(
    <SelectFilterPlugin {...likeProps} />,
    reduxState,
  );

  const input = screen.getByPlaceholderText('Type to search (contains)...');
  const callsBeforeSwitch = setDataMaskMock.mock.calls.length;

  // Same batching as the sibling test above: the keystroke and the switch
  // away from the LIKE operator land in the same update, before the
  // deferred value has a chance to settle on its own.
  act(() => {
    fireEvent.change(input, { target: { value: 'Jen' } });
    rerender(
      <SelectFilterPlugin
        {...buildSelectFilterProps({
          formData: { operatorType: SelectFilterOperatorType.Exact },
          filterState: { value: undefined },
          setDataMask: setDataMaskMock,
        })}
      />,
    );
  });

  await act(async () => {});
  act(() => {
    jest.advanceTimersByTime(1000);
  });

  // Rerendering with fresh (non-memoized) props can independently re-run
  // this plugin's own default-value initialisation, unrelated to the LIKE
  // debounce this test is pinning -- so assert no *new* call carries the
  // 'Jen' ILIKE payload, rather than that setDataMask was never called again.
  const callsSinceSwitch = setDataMaskMock.mock.calls
    .slice(callsBeforeSwitch)
    .map(call => call[0]);
  expect(callsSinceSwitch).not.toContainEqual(
    expect.objectContaining({
      extraFormData: expect.objectContaining({
        filters: [expect.objectContaining({ op: 'ILIKE', val: '%Jen%' })],
      }),
    }),
  );
});

test('switching Exact then back to LIKE does not replay the discarded pending edit', async () => {
  jest.useFakeTimers({ advanceTimers: true });
  const setDataMaskMock = jest.fn();
  const buildProps = (operatorType: SelectFilterOperatorType) =>
    buildSelectFilterProps({
      formData: { operatorType },
      filterState: { value: undefined },
      setDataMask: setDataMaskMock,
    });
  const reduxState = {
    useRedux: true,
    initialState: {
      nativeFilters: {
        filters: { 'test-filter': { name: 'Test Filter' } },
      },
      dataMask: {
        'test-filter': {
          extraFormData: {},
          filterState: { value: undefined },
        },
      },
    },
  };

  const { rerender } = render(
    <SelectFilterPlugin {...buildProps(SelectFilterOperatorType.Contains)} />,
    reduxState,
  );
  const input = screen.getByPlaceholderText('Type to search (contains)...');

  act(() => {
    fireEvent.change(input, { target: { value: 'Jen' } });
    rerender(
      <SelectFilterPlugin {...buildProps(SelectFilterOperatorType.Exact)} />,
    );
  });
  await act(async () => {});
  act(() => {
    jest.advanceTimersByTime(1000);
  });

  const callsBeforeReturn = setDataMaskMock.mock.calls.length;
  rerender(
    <SelectFilterPlugin {...buildProps(SelectFilterOperatorType.Contains)} />,
  );
  await act(async () => {});
  act(() => {
    jest.advanceTimersByTime(1000);
  });

  expect(
    setDataMaskMock.mock.calls.slice(callsBeforeReturn).map(call => call[0]),
  ).not.toContainEqual(
    expect.objectContaining({
      extraFormData: expect.objectContaining({
        filters: [expect.objectContaining({ op: 'ILIKE', val: '%Jen%' })],
      }),
    }),
  );
});

test('clear-all does not restore a LIKE edit still pending in the deferred value', async () => {
  jest.useFakeTimers({ advanceTimers: true });
  const setDataMaskMock = jest.fn();
  const likeProps = buildSelectFilterProps({
    formData: { operatorType: SelectFilterOperatorType.Contains },
    filterState: { value: undefined },
    setDataMask: setDataMaskMock,
  });
  const reduxState = {
    useRedux: true,
    initialState: {
      nativeFilters: {
        filters: { 'test-filter': { name: 'Test Filter' } },
      },
      dataMask: {
        'test-filter': {
          extraFormData: {},
          filterState: { value: undefined },
        },
      },
    },
  };

  const { rerender } = render(
    <SelectFilterPlugin {...likeProps} />,
    reduxState,
  );
  const input = screen.getByPlaceholderText('Type to search (contains)...');

  // Type and fire clear-all in one update, then release the trigger, so the
  // deferred value still holds the typed text when the trigger goes away.
  act(() => {
    fireEvent.change(input, { target: { value: 'Jen' } });
    rerender(
      <SelectFilterPlugin
        {...likeProps}
        clearAllTrigger={{ 'test-filter': true }}
      />,
    );
  });
  const callsBeforeRelease = setDataMaskMock.mock.calls.length;
  rerender(<SelectFilterPlugin {...likeProps} clearAllTrigger={undefined} />);
  await act(async () => {});
  act(() => {
    jest.advanceTimersByTime(1000);
  });

  expect(input).toHaveValue('');
  expect(
    setDataMaskMock.mock.calls.slice(callsBeforeRelease).map(call => call[0]),
  ).not.toContainEqual(
    expect.objectContaining({
      extraFormData: expect.objectContaining({
        filters: [expect.objectContaining({ op: 'ILIKE', val: '%Jen%' })],
      }),
    }),
  );
});

const likeReduxState = {
  useRedux: true,
  initialState: {
    nativeFilters: {
      filters: { 'test-filter': { name: 'Test Filter' } },
    },
    dataMask: {
      'test-filter': {
        extraFormData: {},
        filterState: { value: undefined },
      },
    },
  },
};

test('switching match type discards the pending LIKE edit and clears the displayed text', async () => {
  jest.useFakeTimers({ advanceTimers: true });
  const setDataMaskMock = jest.fn();
  const buildProps = (operatorType: SelectFilterOperatorType) =>
    buildSelectFilterProps({
      formData: { operatorType },
      filterState: { value: undefined },
      setDataMask: setDataMaskMock,
    });

  const { rerender } = render(
    <SelectFilterPlugin {...buildProps(SelectFilterOperatorType.Contains)} />,
    likeReduxState,
  );
  const input = screen.getByPlaceholderText('Type to search (contains)...');

  act(() => {
    fireEvent.change(input, { target: { value: 'Jen' } });
    rerender(
      <SelectFilterPlugin
        {...buildProps(SelectFilterOperatorType.StartsWith)}
      />,
    );
  });
  await act(async () => {});
  act(() => {
    jest.advanceTimersByTime(1000);
  });

  expect(
    screen.getByPlaceholderText('Type to search (starts with)...'),
  ).toHaveValue('');
});

test('re-entering the same LIKE text after a parent reset commits a new mask', async () => {
  jest.useFakeTimers({ advanceTimers: true });
  const setDataMaskMock = jest.fn();
  const buildProps = (value: string[] | undefined, defaultValue?: string[]) =>
    buildSelectFilterProps({
      formData: {
        operatorType: SelectFilterOperatorType.Contains,
        defaultValue,
      },
      filterState: { value },
      setDataMask: setDataMaskMock,
    });
  const containsJen = expect.objectContaining({
    extraFormData: expect.objectContaining({
      filters: [expect.objectContaining({ op: 'ILIKE', val: '%Jen%' })],
    }),
  });

  const { rerender } = render(
    <SelectFilterPlugin {...buildProps(undefined, undefined)} />,
    likeReduxState,
  );
  const input = screen.getByPlaceholderText('Type to search (contains)...');

  fireEvent.change(input, { target: { value: 'Jen' } });
  act(() => {
    jest.advanceTimersByTime(1000);
  });
  expect(setDataMaskMock).toHaveBeenCalledWith(containsJen);

  // The parent echoes the committed value, then resets it to a different
  // default, which moves the committed mask away from 'Jen'.
  rerender(<SelectFilterPlugin {...buildProps(['Jen'])} />);
  rerender(<SelectFilterPlugin {...buildProps(undefined, ['Bob'])} />);
  await act(async () => {});
  expect(input).toHaveValue('');

  setDataMaskMock.mockClear();
  fireEvent.change(input, { target: { value: 'Jen' } });
  await act(async () => {});
  act(() => {
    jest.advanceTimersByTime(1000);
  });
  await act(async () => {});

  expect(setDataMaskMock).toHaveBeenCalledWith(containsJen);
});

test('Clear All publishes an empty server search after a settled search', async () => {
  jest.useFakeTimers({ advanceTimers: true });
  const setDataMaskMock = jest.fn();
  const props = buildSelectFilterProps({
    formData: { searchAllOptions: true, multiSelect: true },
    filterState: { value: ['boy'] },
    setDataMask: setDataMaskMock,
  });

  const { rerender } = render(
    <SelectFilterPlugin {...props} />,
    likeReduxState,
  );
  const [combobox] = screen.getAllByRole('combobox');
  await userEvent.click(combobox);
  await userEvent.type(combobox, 'ab');
  act(() => {
    jest.advanceTimersByTime(1000);
  });
  await waitFor(() => {
    const lastCall = setDataMaskMock.mock.calls.at(-1)?.[0];
    expect(lastCall?.ownState?.search).toBe('ab');
  });

  rerender(
    <SelectFilterPlugin {...props} clearAllTrigger={{ 'test-filter': true }} />,
  );
  await act(async () => {});
  act(() => {
    jest.advanceTimersByTime(1000);
  });

  const lastCall = setDataMaskMock.mock.calls.at(-1)?.[0];
  expect(lastCall?.ownState?.search).toBe('');
});

test('renders standard Select dropdown when operatorType is Exact', () => {
  jest.useFakeTimers({ advanceTimers: true });
  const setDataMaskMock = jest.fn();
  const props = buildSelectFilterProps({
    formData: { operatorType: SelectFilterOperatorType.Exact },
    setDataMask: setDataMaskMock,
  });

  render(<SelectFilterPlugin {...props} />, {
    useRedux: true,
    initialState: {
      nativeFilters: {
        filters: { 'test-filter': { name: 'Test Filter' } },
      },
      dataMask: {
        'test-filter': {
          extraFormData: {
            filters: [{ col: 'gender', op: 'IN', val: ['boy'] }],
          },
          filterState: {
            value: ['boy'],
            label: 'boy',
            excludeFilterValues: true,
          },
        },
      },
    },
  });

  expect(screen.getAllByRole('combobox').length).toBeGreaterThan(0);
});

test('renders created filterState values not in dataset as selectable chips', async () => {
  const props = buildSelectFilterProps({
    formData: { creatable: true },
    filterState: { value: ['custom-created-value'] },
    setDataMask: jest.fn(),
  });
  render(<SelectFilterPlugin {...props} />, {
    useRedux: true,
    initialState: {
      nativeFilters: { filters: { 'test-filter': { name: 'Test Filter' } } },
      dataMask: {
        'test-filter': {
          extraFormData: {},
          filterState: { value: ['custom-created-value'] },
        },
      },
    },
  });
  expect(await screen.findByTitle('custom-created-value')).toBeInTheDocument();
});

test('does not duplicate chip when filterState value is already in the dataset', async () => {
  const props = buildSelectFilterProps({
    formData: { creatable: true },
    filterState: { value: ['boy'] },
    setDataMask: jest.fn(),
  });
  render(<SelectFilterPlugin {...props} />, {
    useRedux: true,
    initialState: {
      nativeFilters: { filters: { 'test-filter': { name: 'Test Filter' } } },
      dataMask: {
        'test-filter': {
          extraFormData: {},
          filterState: { value: ['boy'] },
        },
      },
    },
  });
  await screen.findByTitle('boy');
  expect(screen.queryAllByTitle('boy')).toHaveLength(1);
});

test('renders dashboard select dropdown popup under document body', async () => {
  jest.useFakeTimers({ advanceTimers: true });
  render(<SelectFilterPlugin {...buildSelectFilterProps()} />, {
    useRedux: true,
    initialState: {
      nativeFilters: {
        filters: { 'test-filter': { name: 'Test Filter' } },
      },
      dataMask: {
        'test-filter': {
          extraFormData: {
            filters: [{ col: 'gender', op: 'IN', val: ['boy'] }],
          },
          filterState: {
            value: ['boy'],
            label: 'boy',
            excludeFilterValues: true,
          },
        },
      },
    },
  });

  const [filterSelect] = screen.getAllByRole('combobox');
  await userEvent.click(filterSelect);

  let dropdown: Element | undefined;
  await waitFor(() => {
    dropdown = Array.from(
      document.querySelectorAll('.ant-select-dropdown'),
    ).find(
      element => !element.classList.contains('ant-select-dropdown-hidden'),
    );
    expect(dropdown).toBeDefined();
  });

  expect(dropdown?.parentElement).toBe(document.body);
});

const renderMultiValueSelect = (
  filterBarOrientation?: FilterBarOrientation,
) => {
  const props = buildSelectFilterProps({
    filterState: { value: ['boy', 'girl'] },
    filterBarOrientation,
  });

  return render(<SelectFilterPlugin {...props} />, {
    useRedux: true,
    initialState: {
      nativeFilters: { filters: { 'test-filter': { name: 'Test Filter' } } },
      dataMask: {
        'test-filter': {
          extraFormData: {},
          filterState: { value: ['boy', 'girl'] },
        },
      },
    },
  });
};

test('an orientation-only remount still publishes the clauses of the saved value', () => {
  const setDataMaskMock = jest.fn();
  const renderWithOrientation = (orientation?: FilterBarOrientation) =>
    render(
      <SelectFilterPlugin
        {...buildSelectFilterProps({
          filterState: { value: ['boy'] },
          filterBarOrientation: orientation,
          setDataMask: setDataMaskMock,
        })}
      />,
      { useRedux: true },
    );

  renderWithOrientation(FilterBarOrientation.Vertical).unmount();
  setDataMaskMock.mockClear();

  // The config modal mounts the plugin without an orientation, which reads
  // as an orientation change for this filter id.
  renderWithOrientation(undefined);

  expect(setDataMaskMock).toHaveBeenCalledWith(
    expect.objectContaining({
      extraFormData: { filters: [{ col: 'gender', op: 'IN', val: ['boy'] }] },
      filterState: expect.objectContaining({ value: ['boy'] }),
    }),
  );
});

test('horizontal filter bar collapses multiple selected values to an overflow indicator', () => {
  renderMultiValueSelect(FilterBarOrientation.Horizontal);

  expect(screen.getByText('boy')).toBeVisible();
  expect(screen.queryByText('girl')).not.toBeInTheDocument();
  expect(screen.getByText('+ 1 ...')).toBeVisible();
});

test('vertical filter bar shows every selected value without an overflow indicator', () => {
  renderMultiValueSelect(FilterBarOrientation.Vertical);

  expect(screen.getByText('boy')).toBeVisible();
  expect(screen.getByText('girl')).toBeVisible();
  expect(screen.queryByText(/^\+ \d+ \.\.\.$/)).not.toBeInTheDocument();
});

test('renders select dropdown popup inside the mobile filters drawer', async () => {
  const setDataMask = jest.fn();
  render(
    <Drawer open title="Filters" placement="left">
      <SelectFilterPlugin {...buildSelectFilterProps({ setDataMask })} />
    </Drawer>,
    {
      useRedux: true,
      initialState: {
        nativeFilters: { filters: { 'test-filter': { name: 'Test Filter' } } },
        dataMask: {
          'test-filter': {
            extraFormData: {},
            filterState: { value: ['boy'] },
          },
        },
      },
    },
  );

  const [filterSelect] = screen.getAllByRole('combobox');
  await userEvent.click(filterSelect);

  let dropdown: Element | undefined;
  await waitFor(() => {
    dropdown = Array.from(
      document.querySelectorAll('.ant-select-dropdown'),
    ).find(
      element => !element.classList.contains('ant-select-dropdown-hidden'),
    );
    expect(dropdown).toBeDefined();
  });

  const drawerBody = document.querySelector('.ant-drawer-body');
  expect(dropdown?.parentElement).toBe(drawerBody);

  await userEvent.click(screen.getByTitle('girl'));
  expect(setDataMask).toHaveBeenLastCalledWith(
    expect.objectContaining({
      filterState: expect.objectContaining({ value: ['boy', 'girl'] }),
    }),
  );
});

test('renders select dropdown popup inside the "More filters" popover', async () => {
  const setDataMask = jest.fn();
  render(
    <Popover
      open
      content={
        <SelectFilterPlugin {...buildSelectFilterProps({ setDataMask })} />
      }
    >
      <button type="button">More filters</button>
    </Popover>,
    {
      useRedux: true,
      initialState: {
        nativeFilters: { filters: { 'test-filter': { name: 'Test Filter' } } },
        dataMask: {
          'test-filter': {
            extraFormData: {},
            filterState: { value: ['boy'] },
          },
        },
      },
    },
  );

  const [filterSelect] = screen.getAllByRole('combobox');
  await userEvent.click(filterSelect);

  let dropdown: Element | undefined;
  await waitFor(() => {
    dropdown = Array.from(
      document.querySelectorAll('.ant-select-dropdown'),
    ).find(
      element => !element.classList.contains('ant-select-dropdown-hidden'),
    );
    expect(dropdown).toBeDefined();
  });

  const popover = document.querySelector('.ant-popover');
  expect(dropdown?.parentElement).toBe(popover);

  await userEvent.click(screen.getByTitle('girl'));
  expect(setDataMask).toHaveBeenLastCalledWith(
    expect.objectContaining({
      filterState: expect.objectContaining({ value: ['boy', 'girl'] }),
    }),
  );
});

test('sets dataMask value to null when defaultToFirstItem is true and data is empty (#46166)', async () => {
  const setDataMaskMock = jest.fn();
  const testProps = {
    ...selectMultipleProps,
    formData: {
      ...selectMultipleProps.formData,
      nativeFilterId: 'filter-46166',
      defaultToFirstItem: true,
      defaultValue: undefined,
      multiSelect: false,
    },
    filterState: { value: undefined },
    queriesData: [
      {
        rowcount: 0,
        colnames: ['gender'],
        coltypes: [1],
        data: [],
        applied_filters: [],
        rejected_filters: [],
      },
    ],
  };

  render(
    // @ts-expect-error
    <SelectFilterPlugin
      // @ts-expect-error
      {...transformProps(testProps)}
      setDataMask={setDataMaskMock}
      showOverflow={false}
    />,
    {
      useRedux: true,
      initialState: {
        nativeFilters: {
          filters: {
            'filter-46166': {
              name: 'Test Filter',
            },
          },
        },
        dataMask: {
          'filter-46166': {
            extraFormData: {},
            filterState: { value: undefined },
          },
        },
      },
    },
  );

  await act(async () => {
    await Promise.resolve();
  });

  expect(setDataMaskMock).toHaveBeenLastCalledWith(
    expect.objectContaining({
      filterState: expect.objectContaining({ value: null }),
    }),
  );
});

test('recovers and selects first value when data transitions from empty to populated (#46166)', async () => {
  const setDataMaskMock = jest.fn();
  const testProps = {
    ...selectMultipleProps,
    formData: {
      ...selectMultipleProps.formData,
      nativeFilterId: 'filter-46166-recover',
      defaultToFirstItem: true,
      defaultValue: undefined,
      multiSelect: false,
    },
  };

  const ControlledSelectFilter = ({ data }: { data: any[] }) => {
    const [filterState, setFilterState] = useState<FilterState>({
      value: undefined,
    });
    const handleDataMask = useCallback((dataMask: DataMask) => {
      setDataMaskMock(dataMask);
      setFilterState(prev => ({ ...prev, ...dataMask.filterState }));
    }, []);
    const propsWithData = {
      ...testProps,
      filterState,
      queriesData: [
        {
          rowcount: data.length,
          colnames: ['gender'],
          coltypes: [1],
          data,
          applied_filters: [],
          rejected_filters: [],
        },
      ],
    };
    return (
      // @ts-expect-error
      <SelectFilterPlugin
        // @ts-expect-error
        {...transformProps(propsWithData)}
        setDataMask={handleDataMask}
        showOverflow={false}
      />
    );
  };

  const { rerender } = render(<ControlledSelectFilter data={[]} />, {
    useRedux: true,
    initialState: {
      nativeFilters: {
        filters: {
          'filter-46166-recover': {
            name: 'Test Filter',
          },
        },
      },
      dataMask: {
        'filter-46166-recover': {
          extraFormData: {},
          filterState: { value: undefined },
        },
      },
    },
  });

  await act(async () => {
    await Promise.resolve();
  });

  expect(setDataMaskMock).toHaveBeenLastCalledWith(
    expect.objectContaining({
      filterState: expect.objectContaining({ value: null }),
    }),
  );

  rerender(
    <ControlledSelectFilter data={[{ gender: 'boy' }, { gender: 'girl' }]} />,
  );

  await act(async () => {
    await Promise.resolve();
  });

  expect(setDataMaskMock).toHaveBeenLastCalledWith(
    expect.objectContaining({
      filterState: expect.objectContaining({ value: ['boy'] }),
    }),
  );
});

test('a second parent change drops what the user typed since the first one', async () => {
  // The latch counts rounds rather than flagging one, because a parent can
  // change again while this filter is still resolving the last change. A flag
  // already set would hand this effect nothing to act on, and the edit made in
  // between would be re-applied under the parent's newest value.
  jest.useFakeTimers({ advanceTimers: true });
  const setDataMaskMock = jest.fn();
  const likeProps = buildSelectFilterProps({
    formData: {
      operatorType: SelectFilterOperatorType.Contains,
      defaultValue: null,
    },
    filterState: { value: ['Jen'] },
    setDataMask: setDataMaskMock,
  });
  const reduxState = {
    useRedux: true,
    initialState: {
      nativeFilters: { filters: { 'test-filter': { name: 'Test Filter' } } },
      dataMask: {
        'test-filter': {
          extraFormData: {
            filters: [{ col: 'gender', op: 'ILIKE', val: '%Jen%' }],
          },
          filterState: { value: ['Jen'] },
        },
      },
    },
  };

  const { rerender } = render(
    <SelectFilterPlugin {...likeProps} />,
    reduxState,
  );
  const staged = {
    ...likeProps,
    filterState: { value: null },
  };

  // The first parent change: the latch arrives and the box is emptied.
  rerender(<SelectFilterPlugin {...staged} cascadeReinitPending={1} />);
  const input = screen.getByPlaceholderText('Type to search (contains)...');
  await waitFor(() => {
    expect(input).toHaveValue('');
  });

  // The user types while the re-scoped options are still loading.
  fireEvent.change(input, { target: { value: 'Mar' } });
  expect(input).toHaveValue('Mar');
  setDataMaskMock.mockClear();

  // The parent changes again before this filter resolved the first round.
  rerender(<SelectFilterPlugin {...staged} cascadeReinitPending={2} />);
  await waitFor(() => {
    expect(input).toHaveValue('');
  });

  // The debounce from the discarded edit must not fire now.
  act(() => {
    jest.advanceTimersByTime(1000);
  });
  expect(setDataMaskMock).not.toHaveBeenCalledWith(
    expect.objectContaining({
      filterState: expect.objectContaining({ value: ['Mar'] }),
    }),
  );
});

test('a re-initialization drops a search restored with the dashboard, not just one typed since', async () => {
  // The search lives in the filter's data mask, which outlives any mount of
  // this plugin. After a reload nothing here watched it being typed, so a
  // cascade that keyed on that would leave it scoping the options with
  // nothing on screen to show for it.
  const setDataMaskMock = jest.fn();
  const props = buildSelectFilterProps({
    formData: { searchAllOptions: true, multiSelect: true },
    filterState: { value: ['New York'] },
    setDataMask: setDataMaskMock,
  });

  render(
    <SelectFilterPlugin
      {...props}
      appliedOwnState={{ search: 'york' }}
      filterState={{ value: null }}
      cascadeReinitPending={1}
    />,
    {
      useRedux: true,
      initialState: {
        nativeFilters: { filters: { 'test-filter': { name: 'Test Filter' } } },
        dataMask: {
          'test-filter': {
            extraFormData: {},
            filterState: { value: null },
            ownState: { search: 'york' },
          },
        },
      },
    },
  );

  await waitFor(() => {
    expect(setDataMaskMock).toHaveBeenCalledWith(
      expect.objectContaining({
        ownState: expect.objectContaining({ search: '' }),
      }),
    );
  });
});

test('restoring a first-option filter also restores its exclude mode', async () => {
  const setDataMaskMock = jest.fn();
  const props = buildSelectFilterProps({
    formData: {
      defaultToFirstItem: true,
      defaultValue: undefined,
      inverseSelection: true,
      multiSelect: false,
    },
    filterState: { value: ['girl'], excludeFilterValues: false },
    setDataMask: setDataMaskMock,
  });
  const { rerender } = render(<SelectFilterPlugin {...props} />, {
    useRedux: true,
  });

  rerender(
    <SelectFilterPlugin
      {...props}
      filterState={{}}
      restoredDataMask={{ filterState: {}, extraFormData: {} }}
    />,
  );

  await waitFor(() =>
    expect(setDataMaskMock).toHaveBeenLastCalledWith(
      expect.objectContaining({
        extraFormData: {
          filters: [{ col: 'gender', op: 'NOT IN', val: ['boy'] }],
        },
        filterState: expect.objectContaining({
          value: ['boy'],
          excludeFilterValues: true,
        }),
      }),
    ),
  );
});

test.each([
  ['has no options', [], {}, true],
  ['has only NULL and blank options', [null, '  '], {}, true],
  ['has a real option', [null, 'boy'], {}, false],
  ['is required', [null], { formData: { enableEmptyFilter: true } }, false],
  ['has a selection', [null], { filterState: { value: [null] } }, false],
  ['is refreshing', [], { isRefreshing: true }, false],
  [
    'has a restored database search',
    [],
    {
      formData: { searchAllOptions: true },
      appliedOwnState: { search: 'york' },
    },
    false,
  ],
  [
    'uses text matching',
    [],
    { formData: { operatorType: SelectFilterOperatorType.Contains } },
    false,
  ],
  [
    'has a blank first row in a capped list with more to search',
    [''],
    { formData: { searchAllOptions: true, rowLimit: 1 } },
    false,
  ],
])('marks a filter that %s', (_, values, overrides: any, marked) => {
  const props = {
    ...selectMultipleProps,
    filterState: { value: undefined },
    ...overrides,
    formData: {
      ...selectMultipleProps.formData,
      enableEmptyFilter: false,
      defaultValue: undefined,
      ...overrides.formData,
    },
    queriesData: [
      {
        ...selectMultipleProps.queriesData[0],
        data: values.map(gender => ({ gender })),
      },
    ],
  };
  const { container } = render(
    <SelectFilterPlugin
      {...(transformProps(props as any) as any)}
      setDataMask={jest.fn()}
      appliedOwnState={overrides.appliedOwnState}
      isRefreshing={!!overrides.isRefreshing}
      showOverflow={false}
    />,
    { useRedux: true },
  );
  expect(!!container.querySelector('[data-filter-empty="true"]')).toBe(marked);
});

test('keeps an empty filter marked while its options reload', () => {
  const props = {
    ...selectMultipleProps,
    filterState: { value: undefined },
    formData: {
      ...selectMultipleProps.formData,
      enableEmptyFilter: false,
      defaultValue: undefined,
    },
    queriesData: [{ ...selectMultipleProps.queriesData[0], data: [] }],
  };
  const plugin = (isRefreshing: boolean) => (
    <SelectFilterPlugin
      {...(transformProps(props as any) as any)}
      setDataMask={jest.fn()}
      isRefreshing={isRefreshing}
      showOverflow={false}
    />
  );
  const { container, rerender } = render(plugin(false), { useRedux: true });
  rerender(plugin(true));
  expect(
    container.querySelector('[data-filter-empty="true"]'),
  ).toBeInTheDocument();
});
