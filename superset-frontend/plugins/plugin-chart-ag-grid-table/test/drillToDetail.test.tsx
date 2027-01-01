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
import { render, waitFor } from '@superset-ui/core/spec';
import {
  DateWithFormatter,
  FeatureFlag,
  QueryMode,
  TimeGranularity,
} from '@superset-ui/core';
import { GenericDataType } from '@apache-superset/core/common';
import { ProviderWrapper } from '../../plugin-chart-table/test/testHelpers';
import testData from '../../plugin-chart-table/test/testData';

// Only the context-menu handler is exercised below; the mock below fakes
// its event argument rather than a real ag-grid CellContextMenuEvent, so
// it's typed loosely (unknown) rather than pinned to that library type.
interface CapturedGridProps {
  onCellClicked?: (event: Record<string, unknown>) => void;
  onCellContextMenu?: (event: Record<string, unknown>) => void;
  onSelectionChanged?: (event: Record<string, unknown>) => void;
}

// Capture the props the grid is rendered with, so we can invoke the
// onCellContextMenu handler directly without depending on AG Grid's DOM
// rendering or the (unregistered) Enterprise context-menu module.
const captured: { props?: CapturedGridProps } = {};

jest.mock('@superset-ui/core/components/ThemedAgGridReact', () => ({
  __esModule: true,
  ThemedAgGridReact: (props: CapturedGridProps) => {
    captured.props = props;
    return null;
  },
  AgGridReact: function AgGridReact() {
    return null;
  },
  AllCommunityModule: {},
  ClientSideRowModelModule: {},
  ModuleRegistry: { registerModules: () => undefined },
  setupAGGridModules: () => undefined,
  defaultModules: [],
  themeQuartz: {},
  colorSchemeDark: {},
  colorSchemeLight: {},
}));

// Imported after the mock is declared (jest.mock is hoisted above imports).
// eslint-disable-next-line import/first
import AgGridTableChart from '../src/AgGridTableChart';
// eslint-disable-next-line import/first
import transformProps from '../src/transformProps';

function renderChart(
  onContextMenu: jest.Mock,
  propsOverrides: Record<string, unknown> = {},
  rawFormDataOverrides: Record<string, unknown> = {},
) {
  captured.props = undefined;
  const props = {
    ...transformProps({
      ...testData.basic,
      rawFormData: {
        ...testData.basic.rawFormData,
        ...rawFormDataOverrides,
      },
      hooks: { ...testData.basic.hooks, onContextMenu },
      emitCrossFilters: true,
    }),
    ...propsOverrides,
  };
  const setDataMask = (propsOverrides.setDataMask as jest.Mock) ?? jest.fn();
  render(
    ProviderWrapper({
      children: (
        <AgGridTableChart {...props} setDataMask={setDataMask} slice_id={1} />
      ),
    }),
  );
}

function makeColumn(colId: string, context: Record<string, unknown> = {}) {
  return {
    getColId: () => colId,
    getColDef: () => ({ context }),
  };
}

test('wires an onCellContextMenu handler when onContextMenu is provided', async () => {
  renderChart(jest.fn());
  await waitFor(() => expect(captured.props).toBeDefined());

  expect(typeof captured.props?.onCellContextMenu).toBe('function');
});

test('right-clicking a dimension cell emits drillToDetail, crossFilter and drillBy', async () => {
  const onContextMenu = jest.fn();
  renderChart(onContextMenu);
  await waitFor(() => expect(captured.props?.onCellContextMenu).toBeDefined());

  const preventDefault = jest.fn();
  const stopPropagation = jest.fn();
  const rowData = {
    __timestamp: null,
    name: 'Michael',
    sum__num: 2467063,
    'abc.com': 'foo',
  };

  captured.props?.onCellContextMenu?.({
    column: makeColumn('name'),
    data: rowData,
    value: 'Michael',
    event: {
      preventDefault,
      stopPropagation,
      clientX: 10,
      clientY: 20,
    },
  });

  expect(preventDefault).toHaveBeenCalled();
  expect(stopPropagation).toHaveBeenCalled();
  expect(onContextMenu).toHaveBeenCalledTimes(1);

  const [[clientX, clientY, filters]] = onContextMenu.mock.calls;
  expect(clientX).toBe(10);
  expect(clientY).toBe(20);

  // Non-temporal, non-null column → exact-match filter.
  expect(filters.drillToDetail).toEqual(
    expect.arrayContaining([
      expect.objectContaining({ col: 'name', op: '==', val: 'Michael' }),
      expect.objectContaining({ col: 'abc.com', op: '==', val: 'foo' }),
    ]),
  );
  // Null column → IS NULL filter, not an exact match on null.
  expect(filters.drillToDetail).toEqual(
    expect.arrayContaining([
      expect.objectContaining({ col: '__timestamp', op: 'IS NULL' }),
    ]),
  );

  expect(filters.crossFilter).toBeDefined();
  expect(filters.drillBy).toEqual({
    filters: [{ col: 'name', op: '==', val: 'Michael' }],
    groupbyFieldName: 'groupby',
  });
});

test('right-clicking a temporal cell includes the selected grain in drillBy', async () => {
  const onContextMenu = jest.fn();
  renderChart(onContextMenu, { timeGrain: TimeGranularity.MONTH });
  await waitFor(() => expect(captured.props?.onCellContextMenu).toBeDefined());

  captured.props?.onCellContextMenu?.({
    column: makeColumn('__timestamp'),
    data: { __timestamp: '2020-01-15T12:34:56.000Z', name: 'Michael' },
    value: '2020-01-15T12:34:56.000Z',
    event: {
      preventDefault: jest.fn(),
      stopPropagation: jest.fn(),
      clientX: 0,
      clientY: 0,
    },
  });

  const [[, , filters]] = onContextMenu.mock.calls;
  expect(filters.drillBy).toEqual({
    filters: [
      {
        col: '__timestamp',
        op: '==',
        val: '2020-01-15T12:34:56.000Z',
        grain: TimeGranularity.MONTH,
      },
    ],
    groupbyFieldName: 'groupby',
  });
});

test('right-clicking a second temporal dimension preserves grain in crossFilter and drillBy', async () => {
  const onContextMenu = jest.fn();
  const startDate = '2020-01-15T12:34:56.000Z';
  renderChart(
    onContextMenu,
    {
      timeGrain: TimeGranularity.MONTH,
      columns: [
        {
          key: 'StartDate',
          label: 'StartDate',
          dataType: GenericDataType.Temporal,
          isMetric: false,
          isPercentMetric: false,
          isNumeric: false,
          config: {},
        },
      ],
      data: [{ StartDate: startDate }],
    },
    {
      query_mode: QueryMode.Aggregate,
      groupby: ['StartDate'],
      time_grain_sqla: TimeGranularity.MONTH,
      temporal_columns_lookup: { StartDate: true },
    },
  );
  await waitFor(() => expect(captured.props?.onCellContextMenu).toBeDefined());

  captured.props?.onCellContextMenu?.({
    column: makeColumn('StartDate'),
    data: { StartDate: startDate },
    value: startDate,
    event: {
      preventDefault: jest.fn(),
      stopPropagation: jest.fn(),
      clientX: 0,
      clientY: 0,
    },
  });

  const [[, , filters]] = onContextMenu.mock.calls;
  expect(filters.crossFilter.dataMask.extraFormData.filters).toEqual([
    {
      col: 'StartDate',
      op: 'IN',
      val: [startDate],
      grain: TimeGranularity.MONTH,
    },
  ]);
  expect(filters.drillBy.filters).toEqual([
    {
      col: 'StartDate',
      op: '==',
      val: startDate,
      grain: TimeGranularity.MONTH,
    },
  ]);
});

test('raw temporal cell selection does not add grain to cross filters', async () => {
  const setDataMask = jest.fn();
  const startDate = '2020-01-15T12:34:56.000Z';
  renderChart(
    jest.fn(),
    {
      setDataMask,
      columns: [
        {
          key: 'StartDate',
          label: 'StartDate',
          dataType: GenericDataType.Temporal,
          isMetric: false,
          isPercentMetric: false,
          isNumeric: false,
          config: {},
        },
      ],
      data: [{ StartDate: startDate }],
    },
    {
      query_mode: QueryMode.Raw,
      all_columns: ['StartDate'],
      time_grain_sqla: TimeGranularity.MONTH,
      temporal_columns_lookup: { StartDate: true },
    },
  );
  await waitFor(() => expect(captured.props?.onCellClicked).toBeDefined());

  captured.props?.onCellClicked?.({
    event: { target: null },
    column: makeColumn('StartDate'),
    value: startDate,
    node: { setSelected: jest.fn() },
    api: { getSelectedNodes: () => [] },
  });
  captured.props?.onSelectionChanged?.({
    source: 'checkboxSelected',
    api: { getSelectedRows: () => [{ StartDate: startDate }] },
  });

  expect(setDataMask.mock.calls[0][0].extraFormData.filters).toEqual([
    { col: 'StartDate', op: 'IN', val: [startDate] },
  ]);
});

test('right-clicking a null cell emits an IS NULL drillBy filter with a null val', async () => {
  const onContextMenu = jest.fn();
  renderChart(
    onContextMenu,
    { timeGrain: TimeGranularity.MONTH },
    { temporal_columns_lookup: { __timestamp: true } },
  );
  await waitFor(() => expect(captured.props?.onCellContextMenu).toBeDefined());

  captured.props?.onCellContextMenu?.({
    column: makeColumn('__timestamp'),
    data: { __timestamp: null, name: 'Michael', sum__num: 2467063 },
    value: null,
    event: {
      preventDefault: jest.fn(),
      stopPropagation: jest.fn(),
      clientX: 0,
      clientY: 0,
    },
  });

  const [[, , filters]] = onContextMenu.mock.calls;
  // op and val must agree: IS NULL must carry a null val, not the clicked
  // cell's (possibly wrapped) value.
  expect(filters.drillBy).toEqual({
    filters: [{ col: '__timestamp', op: 'IS NULL', val: null }],
    groupbyFieldName: 'groupby',
  });
  expect(filters.drillBy.filters[0]).not.toHaveProperty('grain');
});

test('right-clicking a blank (empty-string) date cell emits IS NULL, not an equality filter on an invalid date', async () => {
  // A blank temporal value arrives wrapped as DateWithFormatter(input: ''),
  // not null/undefined -- the null checks below must treat that the same
  // as null rather than falling through to the temporal/equality branches,
  // which would build an invalid Date or serialize the filter value as null
  // under an '==' op instead of an 'IS NULL' op.
  const onContextMenu = jest.fn();
  const blankDate = new DateWithFormatter('');
  renderChart(onContextMenu);
  await waitFor(() => expect(captured.props?.onCellContextMenu).toBeDefined());

  captured.props?.onCellContextMenu?.({
    column: makeColumn('__timestamp'),
    data: { __timestamp: blankDate, name: 'Michael', sum__num: 2467063 },
    value: blankDate,
    event: {
      preventDefault: jest.fn(),
      stopPropagation: jest.fn(),
      clientX: 0,
      clientY: 0,
    },
  });

  const [[, , filters]] = onContextMenu.mock.calls;
  expect(filters.drillToDetail).toEqual(
    expect.arrayContaining([
      expect.objectContaining({ col: '__timestamp', op: 'IS NULL' }),
    ]),
  );
  expect(filters.drillBy).toEqual({
    filters: [{ col: '__timestamp', op: 'IS NULL', val: null }],
    groupbyFieldName: 'groupby',
  });
});

test('right-clicking a metric cell omits crossFilter and drillBy', async () => {
  const onContextMenu = jest.fn();
  renderChart(onContextMenu);
  await waitFor(() => expect(captured.props?.onCellContextMenu).toBeDefined());

  captured.props?.onCellContextMenu?.({
    column: makeColumn('sum__num', { isMetric: true }),
    data: { name: 'Michael', sum__num: 2467063 },
    value: 2467063,
    event: {
      preventDefault: jest.fn(),
      stopPropagation: jest.fn(),
      clientX: 0,
      clientY: 0,
    },
  });

  const [[, , filters]] = onContextMenu.mock.calls;
  expect(filters.crossFilter).toBeUndefined();
  expect(filters.drillBy).toBeUndefined();
  // drillToDetail is still populated from the row's dimension columns.
  expect(filters.drillToDetail.length).toBeGreaterThan(0);
});

test('right-clicking a temporal cell with a time grain emits a TEMPORAL_RANGE filter', async () => {
  const onContextMenu = jest.fn();
  renderChart(onContextMenu, { timeGrain: TimeGranularity.DAY });
  await waitFor(() => expect(captured.props?.onCellContextMenu).toBeDefined());

  captured.props?.onCellContextMenu?.({
    column: makeColumn('name'),
    data: {
      __timestamp: '2020-01-01T12:34:56.000Z',
      name: 'Michael',
      sum__num: 2467063,
    },
    value: 'Michael',
    event: {
      preventDefault: jest.fn(),
      stopPropagation: jest.fn(),
      clientX: 0,
      clientY: 0,
    },
  });

  const [[, , filters]] = onContextMenu.mock.calls;
  const timestampFilter = filters.drillToDetail.find(
    (f: { col: string }) => f.col === '__timestamp',
  );
  expect(timestampFilter.op).toBe('TEMPORAL_RANGE');
  // DAY granularity's range starts at the row's own timestamp (not
  // truncated to midnight) and ends at the start of the next UTC day.
  expect(timestampFilter.val).toBe(
    '2020-01-01T12:34:56.000Z : 2020-01-02T00:00:00.000Z',
  );
});

test('a temporal label is sent without a "Z" when datasets bucket in their time zone', async () => {
  const originalFlags = window.featureFlags;
  window.featureFlags = { [FeatureFlag.DatasetTimezoneSqlBucketing]: true };
  const onContextMenu = jest.fn();
  renderChart(onContextMenu, { timeGrain: TimeGranularity.DAY });
  await waitFor(() => expect(captured.props?.onCellContextMenu).toBeDefined());

  captured.props?.onCellContextMenu?.({
    column: makeColumn('name'),
    data: {
      __timestamp: '2020-01-01T12:34:56.000Z',
      name: 'Michael',
      sum__num: 2467063,
    },
    value: 'Michael',
    event: {
      preventDefault: jest.fn(),
      stopPropagation: jest.fn(),
      clientX: 0,
      clientY: 0,
    },
  });

  const [[, , filters]] = onContextMenu.mock.calls;
  const timestampFilter = filters.drillToDetail.find(
    (f: { col: string }) => f.col === '__timestamp',
  );
  window.featureFlags = originalFlags;
  expect(timestampFilter.op).toBe('TEMPORAL_RANGE');
  expect(timestampFilter.val).toBe(
    '2020-01-01T12:34:56.000 : 2020-01-02T00:00:00.000',
  );
});

test('five-second temporal cells emit an exact five-second TEMPORAL_RANGE', async () => {
  const onContextMenu = jest.fn();
  renderChart(onContextMenu, { timeGrain: TimeGranularity.FIVE_SECONDS });
  await waitFor(() => expect(captured.props?.onCellContextMenu).toBeDefined());

  captured.props?.onCellContextMenu?.({
    column: makeColumn('name'),
    data: {
      __timestamp: '2020-01-01T12:34:55.000Z',
      name: 'Michael',
      sum__num: 2467063,
    },
    value: 'Michael',
    event: {
      preventDefault: jest.fn(),
      stopPropagation: jest.fn(),
      clientX: 0,
      clientY: 0,
    },
  });

  const [[, , filters]] = onContextMenu.mock.calls;
  const timestampFilter = filters.drillToDetail.find(
    (f: { col: string }) => f.col === '__timestamp',
  );
  expect(timestampFilter.op).toBe('TEMPORAL_RANGE');
  expect(timestampFilter.val).toBe(
    '2020-01-01T12:34:55.000Z : 2020-01-01T12:35:00.000Z',
  );
});

test('does not call onContextMenu in raw records mode', async () => {
  const onContextMenu = jest.fn();
  // isRawRecords is derived from query_mode inside transformProps; force it
  // here to isolate the handler's own guard from that derivation.
  renderChart(onContextMenu, { isRawRecords: true });
  await waitFor(() => expect(captured.props?.onCellContextMenu).toBeDefined());

  captured.props?.onCellContextMenu?.({
    column: makeColumn('name'),
    data: { name: 'Michael' },
    value: 'Michael',
    event: {
      preventDefault: jest.fn(),
      stopPropagation: jest.fn(),
      clientX: 0,
      clientY: 0,
    },
  });

  expect(onContextMenu).not.toHaveBeenCalled();
});
