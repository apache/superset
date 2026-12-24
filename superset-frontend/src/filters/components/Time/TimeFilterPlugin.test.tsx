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
import { NO_TIME_RANGE } from '@superset-ui/core';
import { act, render as rtlRender } from 'spec/helpers/testing-library';
import TimeFilterPlugin from './TimeFilterPlugin';
import { PluginFilterTimeProps } from './types';

const capturedProps: Array<Record<string, unknown>> = [];
jest.mock(
  'src/explore/components/controls/DateFilterControl',
  () =>
    function MockDateFilterControl(props: Record<string, unknown>) {
      capturedProps.push(props);
      return null;
    },
);

const mockSetDataMask = jest.fn();
const mockSetFilterActive = jest.fn();
const mockSetHoveredFilter = jest.fn();
const mockUnsetHoveredFilter = jest.fn();
const mockSetFocusedFilter = jest.fn();
const mockUnsetFocusedFilter = jest.fn();

const defaultProps: PluginFilterTimeProps = {
  behaviors: [],
  data: [],
  formData: {
    datasource: '3__table',
    viz_type: 'filter_time',
    groupby: [],
    adhoc_filters: [],
    extra_filters: [],
    extra_form_data: {},
    granularity_sqla: 'ds',
    time_range_endpoints: ['inclusive', 'exclusive'],
    url_params: {},
    height: 300,
    width: 300,
    nativeFilterId: 'filter-1',
    inView: true,
  },
  filterState: {
    value: null,
    validateStatus: undefined,
    validateMessage: undefined,
  },
  height: 300,
  width: 300,
  setDataMask: mockSetDataMask,
  setFilterActive: mockSetFilterActive,
  setHoveredFilter: mockSetHoveredFilter,
  unsetHoveredFilter: mockUnsetHoveredFilter,
  setFocusedFilter: mockSetFocusedFilter,
  unsetFocusedFilter: mockUnsetFocusedFilter,
  inputRef: { current: null },
};

const CUSTOM_PRESETS = ['Last 5 minutes', 'Last 2 hours'];

// TimeFilterPlugin reads the dashboard's custom_time_presets from the store,
// so every render needs a redux Provider.
const render = (ui: Parameters<typeof rtlRender>[0]) =>
  rtlRender(ui, {
    useRedux: true,
    initialState: {
      dashboardInfo: { metadata: { custom_time_presets: CUSTOM_PRESETS } },
    },
  });

beforeEach(() => {
  capturedProps.length = 0;
  mockSetDataMask.mockClear();
});

test('passes formData.displayFormat through to the underlying date filter control', () => {
  render(
    <TimeFilterPlugin
      {...defaultProps}
      formData={{ ...defaultProps.formData, displayFormat: '%d-%m-%Y' }}
    />,
  );

  expect(capturedProps).toHaveLength(1);
  expect(capturedProps[0]).toMatchObject({ displayFormat: '%d-%m-%Y' });
});

test('passes an undefined displayFormat through when none is configured', () => {
  render(<TimeFilterPlugin {...defaultProps} />);

  expect(capturedProps).toHaveLength(1);
  expect(capturedProps[0].displayFormat).toBeUndefined();
});

const chooseTimeRange = (value?: string) => {
  const { onChange } = capturedProps[capturedProps.length - 1] as {
    onChange: (timeRange?: string) => void;
  };
  act(() => onChange(value));
};

test('choosing a time range emits time_range through setDataMask', () => {
  render(<TimeFilterPlugin {...defaultProps} />);
  mockSetDataMask.mockClear();

  chooseTimeRange('Last week');

  expect(mockSetDataMask).toHaveBeenCalledWith({
    extraFormData: { time_range: 'Last week' },
    filterState: { value: 'Last week' },
  });
});

test('clearing the time range emits an empty value through setDataMask', () => {
  render(
    <TimeFilterPlugin
      {...defaultProps}
      filterState={{ ...defaultProps.filterState, value: 'Last week' }}
    />,
  );
  mockSetDataMask.mockClear();

  chooseTimeRange(NO_TIME_RANGE);

  expect(mockSetDataMask).toHaveBeenCalledWith({
    extraFormData: {},
    filterState: { value: undefined },
  });
});

test('passes the dashboard custom_time_presets through to the underlying date filter control', () => {
  render(<TimeFilterPlugin {...defaultProps} />);

  expect(capturedProps).toHaveLength(1);
  expect(capturedProps[0]).toMatchObject({ customTimePresets: CUSTOM_PRESETS });
});
