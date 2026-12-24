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
import { QueryMode } from '@superset-ui/core';
import { GenericDataType } from '@apache-superset/core/common';
import { render, waitFor } from '@superset-ui/core/spec';
import { ProviderWrapper } from '../../plugin-chart-table/test/testHelpers';
import testData from '../../plugin-chart-table/test/testData';

// Capture the props the grid is rendered with, so the cross-filter handlers
// can be driven without depending on AG Grid's DOM rendering.
const captured: { props?: Record<string, any> } = {};

jest.mock('@superset-ui/core/components/ThemedAgGridReact', () => ({
  __esModule: true,
  ThemedAgGridReact: (props: Record<string, any>) => {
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

// eslint-disable-next-line import/first
import AgGridTableChart from '../src/AgGridTableChart';
// eslint-disable-next-line import/first
import transformProps from '../src/transformProps';
// eslint-disable-next-line import/first
import getCellClass from '../src/utils/getCellClass';
// eslint-disable-next-line import/first
import { getCrossFilterDataMask } from '../src/utils/getCrossFilterDataMask';
// eslint-disable-next-line import/first
import { InputColumn } from '../src/types';

const notFilterableProps = (sliceId: number) => ({
  ...testData.basic,
  formData: { ...testData.basic.formData, sliceId },
  rawFormData: { ...testData.basic.rawFormData, slice_id: sliceId },
  datasource: {
    ...testData.basic.datasource,
    columns: [{ column_name: 'name', filterable: false } as any],
  },
});

const adhocLabelProps = (sliceId: number) => ({
  ...testData.basic,
  formData: { ...testData.basic.formData, sliceId },
  rawFormData: {
    ...testData.basic.rawFormData,
    slice_id: sliceId,
    query_mode: QueryMode.Aggregate,
    groupby: [
      {
        sqlExpression: 'name',
        label: 'Name_Renamed',
        expressionType: 'SQL' as const,
      },
    ],
    metrics: ['sum__num'],
  },
  queriesData: [
    {
      ...testData.basic.queriesData[0],
      colnames: ['Name_Renamed', 'sum__num'],
      coltypes: [GenericDataType.String, GenericDataType.Numeric],
      data: [
        { Name_Renamed: 'Michael', sum__num: 2467063 },
        { Name_Renamed: 'Joe', sum__num: 2467 },
      ],
    },
  ],
});

function renderChart(
  chartProps: Parameters<typeof transformProps>[0],
  setDataMask: jest.Mock,
  onContextMenu?: jest.Mock,
) {
  captured.props = undefined;
  render(
    ProviderWrapper({
      children: (
        <AgGridTableChart
          {...transformProps(chartProps)}
          emitCrossFilters
          filters={{}}
          setDataMask={setDataMask}
          onContextMenu={onContextMenu}
          slice_id={chartProps.rawFormData.slice_id as number}
        />
      ),
    }),
  );
}

const clickEvent = (colId: string, value: string) => {
  const node = { setSelected: jest.fn() };
  return {
    column: { getColId: () => colId, getColDef: () => ({ context: {} }) },
    node,
    api: { getSelectedNodes: () => [node] },
    value,
    event: { target: document.createElement('span'), detail: 1 },
  };
};

const selectionEvent = (rows: Record<string, unknown>[]) => ({
  source: 'rowClicked',
  api: { getSelectedRows: () => rows },
});

test('transformProps marks dataset columns that are not filterable', () => {
  const { columns } = transformProps(notFilterableProps(9101));
  expect(columns.find(col => col.key === 'name')?.isFilterable).toBe(false);
  expect(
    columns.find(col => col.key === 'abc.com')?.isFilterable,
  ).toBeUndefined();
});

test('clicking a cell in a not-filterable column emits no cross-filter', async () => {
  const setDataMask = jest.fn();
  renderChart(notFilterableProps(9102), setDataMask);
  await waitFor(() => expect(captured.props?.onCellClicked).toBeDefined());

  captured.props?.onCellClicked(clickEvent('name', 'Michael'));
  captured.props?.onSelectionChanged(selectionEvent([{ name: 'Michael' }]));

  expect(setDataMask).not.toHaveBeenCalled();
});

test('a dataset column without a filterable field still cross-filters', async () => {
  const props = {
    ...notFilterableProps(9112),
    datasource: {
      ...testData.basic.datasource,
      columns: [{ column_name: 'name' } as any],
    },
  };
  expect(
    transformProps(props).columns.find(col => col.key === 'name')?.isFilterable,
  ).toBeUndefined();

  const setDataMask = jest.fn();
  renderChart(props, setDataMask);
  await waitFor(() => expect(captured.props?.onCellClicked).toBeDefined());

  captured.props?.onCellClicked(clickEvent('name', 'Michael'));
  captured.props?.onSelectionChanged(selectionEvent([{ name: 'Michael' }]));

  expect(setDataMask).toHaveBeenCalledTimes(1);
});

test('clicking a not-filterable column after a filterable one sends nothing', async () => {
  const setDataMask = jest.fn();
  renderChart(notFilterableProps(9103), setDataMask);
  await waitFor(() => expect(captured.props?.onCellClicked).toBeDefined());

  captured.props?.onCellClicked(clickEvent('abc.com', 'foo'));
  captured.props?.onCellClicked(clickEvent('name', 'Michael'));
  captured.props?.onSelectionChanged(
    selectionEvent([{ name: 'Michael', 'abc.com': 'foo' }]),
  );

  expect(setDataMask).not.toHaveBeenCalled();
});

test('a renamed adhoc column follows the filterable flag of its dataset column', async () => {
  const props = {
    ...adhocLabelProps(9110),
    datasource: notFilterableProps(9110).datasource,
  };
  expect(
    transformProps(props).columns.find(col => col.key === 'Name_Renamed')
      ?.isFilterable,
  ).toBe(false);

  const setDataMask = jest.fn();
  renderChart(props, setDataMask);
  await waitFor(() => expect(captured.props?.onCellClicked).toBeDefined());

  captured.props?.onCellClicked(clickEvent('Name_Renamed', 'Michael'));
  captured.props?.onSelectionChanged(
    selectionEvent([{ Name_Renamed: 'Michael', sum__num: 2467063 }]),
  );

  expect(setDataMask).not.toHaveBeenCalled();
});

test('pointing a renamed adhoc column at another expression updates its filterable flag', () => {
  const props = {
    ...adhocLabelProps(9111),
    datasource: notFilterableProps(9111).datasource,
  };
  transformProps(props);
  const { columns } = transformProps({
    ...props,
    rawFormData: {
      ...props.rawFormData,
      groupby: [
        {
          sqlExpression: 'UPPER(name)',
          label: 'Name_Renamed',
          expressionType: 'SQL' as const,
        },
      ],
    },
  });
  expect(
    columns.find(col => col.key === 'Name_Renamed')?.isFilterable,
  ).toBeUndefined();
});

test('the context menu offers no cross-filter for a not-filterable column', async () => {
  const onContextMenu = jest.fn();
  renderChart(notFilterableProps(9104), jest.fn(), onContextMenu);
  await waitFor(() => expect(captured.props?.onCellContextMenu).toBeDefined());

  captured.props?.onCellContextMenu({
    column: { getColId: () => 'name', getColDef: () => ({ context: {} }) },
    data: { name: 'Michael' },
    value: 'Michael',
    event: { preventDefault: jest.fn(), stopPropagation: jest.fn() },
  });

  expect(onContextMenu).toHaveBeenCalledTimes(1);
  expect(onContextMenu.mock.calls[0][2].crossFilter).toBeUndefined();
});

test('getCellClass leaves the filter cursor off not-filterable columns', () => {
  const col = { key: 'name', isMetric: false } as InputColumn;
  expect(
    getCellClass({ col, emitCrossFilters: true } as any).includes(
      'dt-is-filter',
    ),
  ).toBe(true);
  expect(
    getCellClass({
      col: { ...col, isFilterable: false },
      emitCrossFilters: true,
    } as any).includes('dt-is-filter'),
  ).toBe(false);
});

test('transformProps maps custom labels of adhoc columns to their expression', () => {
  expect(transformProps(adhocLabelProps(9105)).columnLabelToNameMap).toEqual({
    Name_Renamed: 'name',
  });
});

test('transformProps leaves physical columns and same-label adhoc columns out of the map', () => {
  const props = adhocLabelProps(9106);
  expect(
    transformProps({
      ...props,
      rawFormData: {
        ...props.rawFormData,
        groupby: [
          'abc.com',
          {
            sqlExpression: 'name',
            label: 'name',
            expressionType: 'SQL' as const,
          },
        ],
      },
    }).columnLabelToNameMap,
  ).toEqual({});
});

test('cross-filtering an adhoc column with a custom label emits the expression', async () => {
  const setDataMask = jest.fn();
  renderChart(adhocLabelProps(9107), setDataMask);
  await waitFor(() => expect(captured.props?.onCellClicked).toBeDefined());

  captured.props?.onCellClicked(clickEvent('Name_Renamed', 'Michael'));
  captured.props?.onSelectionChanged(
    selectionEvent([{ Name_Renamed: 'Michael', sum__num: 2467063 }]),
  );

  expect(setDataMask).toHaveBeenCalledTimes(1);
  const [[mask]] = setDataMask.mock.calls;
  expect(mask.extraFormData.filters).toEqual([
    { col: 'name', op: 'IN', val: ['Michael'] },
  ]);
  // The filter state keeps the label, which the table highlights against.
  expect(mask.filterState.filters).toEqual({ Name_Renamed: ['Michael'] });
});

test('getCrossFilterDataMask resolves the label for the emitted filter only', () => {
  const { dataMask } = getCrossFilterDataMask({
    key: 'Name_Renamed',
    value: 'Michael',
    filters: {},
    isActiveFilterValue: () => false,
    timestampFormatter: String,
    columnLabelToNameMap: { Name_Renamed: 'name' },
  });
  expect(dataMask.extraFormData.filters).toEqual([
    { col: 'name', op: 'IN', val: ['Michael'] },
  ]);
  expect(dataMask.filterState.filters).toEqual({
    Name_Renamed: ['Michael'],
  });
});
