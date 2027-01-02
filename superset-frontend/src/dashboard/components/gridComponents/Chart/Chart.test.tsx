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
import { useEffect } from 'react';
import { act, fireEvent, render, waitFor } from 'spec/helpers/testing-library';
import {
  DatasourceType,
  FeatureFlag,
  SupersetClient,
  TimeGranularity,
  VizType,
} from '@superset-ui/core';
import * as redux from 'redux';
import { configureStore } from '@reduxjs/toolkit';
import reducerIndex from 'spec/helpers/reducerIndex';
import { updateDataMask } from 'src/dataMask/actions';
import { convertAgGridStateToOwnState } from '../../../../../plugins/plugin-chart-ag-grid-table/src/stateConversion';
import buildTreeQuery from '../../../../../plugins/plugin-chart-ag-grid-table/src/TreeTable/buildQuery';
import { TreeTableOwnState } from '../../../../../plugins/plugin-chart-ag-grid-table/src/TreeTable/types';

import * as toasts from 'src/components/MessageToasts/actions';
import * as exploreUtils from 'src/explore/exploreUtils';
import * as downloadReason from 'src/utils/downloadReason';
import * as downloadAsPdf from 'src/utils/downloadAsPdf';
import * as tableToPdf from 'src/utils/tableToPdf';
import * as chartStateConverter from '../../../util/chartStateConverter';
import { sliceEntitiesForChart as sliceEntities } from 'spec/fixtures/mockSliceEntities';
import mockDatasource from 'spec/fixtures/mockDatasource';
import chartQueries, {
  sliceId as queryId,
} from 'spec/fixtures/mockChartQueries';
import {
  AutoRefreshProvider,
  useAutoRefreshContext,
} from 'src/dashboard/contexts/AutoRefreshContext';
import Chart from './Chart';
import {
  DashboardDatasetsContext,
  type DashboardDatasetsContextValue,
} from 'src/dashboard/contexts/DashboardDatasetsContext';
import { buildQuery as buildTableQuery } from '../../../../../plugins/plugin-chart-table/src/buildQuery';
import { buildQueryUncached as buildInteractiveQuery } from '../../../../../plugins/plugin-chart-ag-grid-table/src/buildQuery';
import type { TableChartFormData } from '../../../../../plugins/plugin-chart-table/src/types';

let capturedChartContainerProps: Record<string, unknown> = {};
jest.mock('src/components/Chart/ChartContainer', () => {
  const MockChartContainer = (props: Record<string, unknown>) => {
    capturedChartContainerProps = props;
    return <div data-test="chart-container" />;
  };
  return { __esModule: true, default: MockChartContainer };
});

const props = {
  id: queryId,
  width: 100,
  height: 100,
  updateSliceName() {},
  // from redux
  maxRows: 500, // will be overwritten with SQL_MAX_ROW from conf
  formData: chartQueries[queryId].form_data,
  datasource: (mockDatasource as Record<string, unknown>)[
    sliceEntities.slices[queryId].datasource
  ],
  sliceName: sliceEntities.slices[queryId].slice_name,
  timeout: 60,
  filters: {},
  refreshChart() {},
  toggleExpandSlice() {},
  addFilter() {},
  logEvent() {},
  handleToggleFullSize() {},
  changeFilter() {},
  setFocusedFilterField() {},
  unsetFocusedFilterField() {},
  addSuccessToast() {},
  addDangerToast() {},
  exportCSV() {},
  exportFullCSV() {},
  exportXLSX() {},
  exportFullXLSX() {},
  componentId: 'test',
  dashboardId: 111,
};

const defaultState = {
  charts: chartQueries,
  sliceEntities: {
    ...sliceEntities,
    slices: {
      [queryId]: {
        ...sliceEntities.slices[queryId],
        description_markdown: 'markdown',
        viz_type: VizType.Table,
      },
    },
  },
  datasources: mockDatasource,
  dashboardState: { editMode: false, expandedSlices: {} },
  dashboardInfo: {
    id: props.dashboardId,
    superset_can_explore: false,
    superset_can_share: false,
    superset_can_download: false,
    common: { conf: { SUPERSET_WEBSERVER_TIMEOUT: 0, SQL_MAX_ROW: 666 } },
  },
  dashboardLayout: {
    present: {},
    past: [],
    future: [],
  },
};

function setup(
  overrideProps: Record<string, unknown> = {},
  overrideState: Record<string, unknown> = {},
  currentDatasets: DashboardDatasetsContextValue | null = null,
) {
  const chart = <Chart {...props} {...overrideProps} />;
  return render(
    currentDatasets ? (
      <DashboardDatasetsContext.Provider value={currentDatasets}>
        {chart}
      </DashboardDatasetsContext.Provider>
    ) : (
      chart
    ),
    {
      useRedux: true,
      useRouter: true,
      initialState: { ...defaultState, ...overrideState },
    },
  );
}

function StartAutoRefreshFor({ chartIds }: { chartIds: number[] }) {
  const { startAutoRefresh } = useAutoRefreshContext();
  useEffect(() => {
    startAutoRefresh(chartIds);
  }, [chartIds, startAutoRefresh]);
  return null;
}

function setupDuringUnrelatedAutoRefresh(
  refreshingChartIds: number[],
  overrideProps: Record<string, unknown> = {},
  overrideState: Record<string, unknown> = {},
) {
  return render(
    <AutoRefreshProvider>
      <StartAutoRefreshFor chartIds={refreshingChartIds} />
      <Chart {...props} {...overrideProps} />
    </AutoRefreshProvider>,
    {
      useRedux: true,
      useRouter: true,
      initialState: { ...defaultState, ...overrideState },
    },
  );
}

const refreshChart = jest.fn();
const logEvent = jest.fn();
const changeFilter = jest.fn();
const addSuccessToast = jest.fn();
const addDangerToast = jest.fn();
const toggleExpandSlice = jest.fn();
const setFocusedFilterField = jest.fn();
const unsetFocusedFilterField = jest.fn();
beforeAll(() => {
  jest.spyOn(redux, 'bindActionCreators').mockImplementation(() => ({
    refreshChart,
    logEvent,
    changeFilter,
    addSuccessToast,
    addDangerToast,
    addWarningToast: jest.fn(),
    addInfoToast: jest.fn(() => ({ payload: { id: 'progress' } })),
    removeToast: jest.fn(),
    toggleExpandSlice,
    setFocusedFilterField,
    unsetFocusedFilterField,
  }));
});

afterEach(() => {
  jest.clearAllMocks();
});

test('shows the loading spinner for a chart that starts loading outside the in-flight auto-refresh batch', () => {
  setupDuringUnrelatedAutoRefresh([queryId + 1], undefined, {
    charts: {
      ...defaultState.charts,
      [queryId]: {
        ...defaultState.charts[queryId],
        chartStatus: 'loading',
      },
    },
  });

  expect(capturedChartContainerProps.suppressLoadingSpinner).toBe(false);
});

test('suppresses the loading spinner for a chart included in the in-flight auto-refresh batch', () => {
  setupDuringUnrelatedAutoRefresh([queryId], undefined, {
    charts: {
      ...defaultState.charts,
      [queryId]: {
        ...defaultState.charts[queryId],
        chartStatus: 'loading',
      },
    },
  });

  expect(capturedChartContainerProps.suppressLoadingSpinner).toBe(true);
});

test('names the chart wrapper with its description and a figure role', () => {
  const { container } = setup(
    {},
    {
      sliceEntities: {
        ...sliceEntities,
        slices: {
          [queryId]: {
            ...sliceEntities.slices[queryId],
            description: 'Catalogue indicator: notifiable-cases.',
            viz_type: VizType.Table,
          },
        },
      },
    },
  );
  const wrapper = container.querySelector('.dashboard-chart');
  expect(wrapper).toHaveAttribute('role', 'figure');
  expect(wrapper).toHaveAttribute(
    'aria-label',
    'Catalogue indicator: notifiable-cases.',
  );
});

test('leaves the chart wrapper without a role or aria-label when there is no description', () => {
  const { container } = setup();
  const wrapper = container.querySelector('.dashboard-chart');
  expect(wrapper).toBeInTheDocument();
  expect(wrapper).not.toHaveAttribute('role');
  expect(wrapper).not.toHaveAttribute('aria-label');
});

test('should render a SliceHeader', () => {
  const { getByTestId, container } = setup();
  expect(getByTestId('slice-header')).toBeInTheDocument();
  expect(container.querySelector('.slice_description')).not.toBeInTheDocument();
});

test('shows the localized name when the panel is not overridden', () => {
  const { getByText } = setup(
    { sliceName: sliceEntities.slices[queryId].slice_name },
    {
      sliceEntities: {
        ...defaultState.sliceEntities,
        slices: {
          [queryId]: {
            ...defaultState.sliceEntities.slices[queryId],
            localized_name: 'Ventes',
          },
        },
      },
    },
  );
  expect(getByText('Ventes')).toBeInTheDocument();
  expect(capturedChartContainerProps.sliceName).toBe('Ventes');
});

test('keeps a panel title override instead of the localized name', () => {
  // The override is authored on this dashboard and has no translation, so the
  // localized value -- which is resolved from the canonical name, and equals it
  // when translation is off -- must not replace it.
  const { getByText, queryByText } = setup(
    { sliceName: 'Q2 Sales' },
    {
      sliceEntities: {
        ...defaultState.sliceEntities,
        slices: {
          [queryId]: {
            ...defaultState.sliceEntities.slices[queryId],
            localized_name: 'Ventes',
          },
        },
      },
    },
  );
  expect(getByText('Q2 Sales')).toBeInTheDocument();
  expect(queryByText('Ventes')).not.toBeInTheDocument();
  expect(capturedChartContainerProps.sliceName).toBe('Q2 Sales');
});

test('should render a ChartContainer', () => {
  const { getByTestId } = setup();
  expect(getByTestId('chart-container')).toBeInTheDocument();
});

test('uses current semantic dimensions instead of a saved stale temporal lookup', () => {
  const savedFormData = {
    ...chartQueries[queryId].form_data,
    datasource: '2__semantic_view',
    viz_type: VizType.Table,
    metrics: ['orders'],
    groupby: ['event_time'],
    granularity: undefined,
    time_grain_sqla: TimeGranularity.DAY,
    temporal_columns_lookup: { event_time: false },
  };
  setup(
    {},
    {
      charts: {
        ...defaultState.charts,
        [queryId]: {
          ...defaultState.charts[queryId],
          form_data: savedFormData,
        },
      },
      datasources: {
        '2__semantic_view': {
          ...mockDatasource['7__table'],
          type: DatasourceType.SemanticView,
          columns: [{ column_name: 'event_time', is_dttm: false }],
        },
      },
      dashboardState: {
        ...defaultState.dashboardState,
        datasetsStatus: 'complete',
      },
    },
    {
      dashboardId: props.dashboardId,
      datasets: [
        {
          uid: '2__semantic_view',
          type: DatasourceType.SemanticView,
          columns: [{ column_name: 'event_time', is_dttm: true }],
        },
      ],
    },
  );

  const formData = capturedChartContainerProps.formData as TableChartFormData;
  expect(formData.temporal_columns_lookup).toEqual({ event_time: true });
  expect(buildTableQuery(formData).queries[0].columns).toEqual(
    expect.arrayContaining([
      expect.objectContaining({
        label: 'event_time',
        timeGrain: TimeGranularity.DAY,
      }),
    ]),
  );
  expect(buildTableQuery(formData).queries[0].extras?.time_grain_sqla).toBe(
    TimeGranularity.DAY,
  );
  expect(savedFormData.temporal_columns_lookup).toEqual({ event_time: false });
});

test('keeps a saved semantic grain when current datasource metadata is unavailable', () => {
  const savedFormData = {
    ...chartQueries[queryId].form_data,
    datasource: '2__semantic_view',
    viz_type: VizType.Table,
    metrics: ['orders'],
    groupby: ['event_time'],
    granularity: undefined,
    time_grain_sqla: TimeGranularity.DAY,
    temporal_columns_lookup: { event_time: false },
  };
  setup(
    {},
    {
      charts: {
        ...defaultState.charts,
        [queryId]: {
          ...defaultState.charts[queryId],
          form_data: savedFormData,
        },
      },
      datasources: {},
    },
  );

  const formData = capturedChartContainerProps.formData as TableChartFormData;
  expect(formData.temporal_columns_lookup).toBeUndefined();
  expect(buildTableQuery(formData).queries[0].extras?.time_grain_sqla).toBe(
    TimeGranularity.DAY,
  );
  expect(savedFormData.temporal_columns_lookup).toEqual({ event_time: false });
});

test('ignores prior dashboard metadata while current datasets are loading', () => {
  const savedFormData = {
    ...chartQueries[queryId].form_data,
    datasource: '2__semantic_view',
    viz_type: VizType.Table,
    metrics: ['orders'],
    groupby: ['event_time'],
    granularity: undefined,
    time_grain_sqla: TimeGranularity.DAY,
    temporal_columns_lookup: { event_time: false },
  };
  setup(
    {},
    {
      charts: {
        ...defaultState.charts,
        [queryId]: {
          ...defaultState.charts[queryId],
          form_data: savedFormData,
        },
      },
      datasources: {
        '2__semantic_view': {
          ...mockDatasource['7__table'],
          type: DatasourceType.SemanticView,
          columns: [{ column_name: 'event_time', is_dttm: false }],
        },
      },
      dashboardState: {
        ...defaultState.dashboardState,
        datasetsStatus: 'loading',
      },
    },
  );

  const formData = capturedChartContainerProps.formData as TableChartFormData;
  expect(formData.temporal_columns_lookup).toBeUndefined();
  expect(buildTableQuery(formData).queries[0].extras?.time_grain_sqla).toBe(
    TimeGranularity.DAY,
  );
});

test('ignores prior metadata when a completed response omits the semantic source', () => {
  const savedFormData = {
    ...chartQueries[queryId].form_data,
    datasource: '2__semantic_view',
    viz_type: VizType.Table,
    metrics: ['orders'],
    groupby: ['event_time'],
    granularity: undefined,
    time_grain_sqla: TimeGranularity.DAY,
    temporal_columns_lookup: { event_time: false },
  };
  setup(
    {},
    {
      charts: {
        ...defaultState.charts,
        [queryId]: {
          ...defaultState.charts[queryId],
          form_data: savedFormData,
        },
      },
      datasources: {
        '2__semantic_view': {
          ...mockDatasource['7__table'],
          type: DatasourceType.SemanticView,
          columns: [{ column_name: 'event_time', is_dttm: false }],
        },
      },
      dashboardState: {
        ...defaultState.dashboardState,
        datasetsStatus: 'complete',
      },
    },
    { dashboardId: props.dashboardId, datasets: [] },
  );

  const formData = capturedChartContainerProps.formData as TableChartFormData;
  expect(formData.temporal_columns_lookup).toBeUndefined();
  expect(buildTableQuery(formData).queries[0].extras?.time_grain_sqla).toBe(
    TimeGranularity.DAY,
  );
});

test.each([VizType.Table, VizType.TableAgGrid])(
  'omits a dormant semantic grain for %s when current metadata proves the axis non-temporal',
  vizType => {
    const savedFormData = {
      ...chartQueries[queryId].form_data,
      datasource: '2__semantic_view',
      viz_type: vizType,
      metrics: ['orders'],
      groupby: ['country'],
      granularity: undefined,
      time_grain_sqla: TimeGranularity.DAY,
      temporal_columns_lookup: { country: true },
    };
    setup(
      {},
      {
        charts: {
          ...defaultState.charts,
          [queryId]: {
            ...defaultState.charts[queryId],
            form_data: savedFormData,
          },
        },
        datasources: {
          '2__semantic_view': {
            ...mockDatasource['7__table'],
            type: DatasourceType.SemanticView,
            columns: [{ column_name: 'country', is_dttm: false }],
          },
        },
        dashboardState: {
          ...defaultState.dashboardState,
          datasetsStatus: 'complete',
        },
      },
      {
        dashboardId: props.dashboardId,
        datasets: [
          {
            uid: '2__semantic_view',
            type: DatasourceType.SemanticView,
            columns: [{ column_name: 'country', is_dttm: false }],
          },
        ],
      },
    );

    const formData = capturedChartContainerProps.formData as TableChartFormData;
    expect(formData.temporal_columns_lookup).toEqual({ country: false });
    expect(
      (vizType === VizType.Table ? buildTableQuery : buildInteractiveQuery)(
        formData,
      ).queries[0].extras,
    ).not.toHaveProperty('time_grain_sqla');
  },
);

test('leaves saved SQL dataset lookup unchanged on dashboards', () => {
  const savedFormData = {
    ...chartQueries[queryId].form_data,
    datasource: '11__table',
    temporal_columns_lookup: { event_time: false },
  };
  setup(
    {},
    {
      charts: {
        ...defaultState.charts,
        [queryId]: {
          ...defaultState.charts[queryId],
          form_data: savedFormData,
        },
      },
    },
  );

  const formData = capturedChartContainerProps.formData as TableChartFormData;
  expect(formData.temporal_columns_lookup).toEqual({ event_time: false });
});

const noDescriptionRenderInputs = ([undefined, false, true] as const).flatMap(
  sliceExpanded =>
    ([undefined, false, true] as const).map(allExpanded => ({
      sliceExpanded,
      allExpanded,
    })),
);

test.each(noDescriptionRenderInputs)(
  'should not render a description when it has none, expandedSlices=$sliceExpanded and expandAllSlices=$allExpanded',
  ({ sliceExpanded, allExpanded }) => {
    const { container } = setup(
      {},
      {
        dashboardState: {
          ...defaultState.dashboardState,
          expandedSlices: { [props.id]: sliceExpanded },
          expandAllSlices: allExpanded,
        },
        sliceEntities: {
          ...sliceEntities,
          slices: {
            [queryId]: {
              ...sliceEntities.slices[queryId],
              description_markdown: undefined,
              owners: [],
              viz_type: VizType.Table,
            },
          },
        },
      },
    );
    expect(
      container.querySelector('.slice_description'),
    ).not.toBeInTheDocument();
  },
);

const chartDescriptionRenderInputs = [
  { expandSlice: undefined, expandAllSlices: undefined, result: false },
  { expandSlice: undefined, expandAllSlices: false, result: false },
  { expandSlice: undefined, expandAllSlices: true, result: true },
  { expandSlice: false, expandAllSlices: undefined, result: false },
  { expandSlice: false, expandAllSlices: false, result: false },
  { expandSlice: false, expandAllSlices: true, result: false },
  { expandSlice: true, expandAllSlices: undefined, result: true },
  { expandSlice: true, expandAllSlices: false, result: true },
  { expandSlice: true, expandAllSlices: true, result: true },
];

test.each(chartDescriptionRenderInputs)(
  'should $result render a description if it has one, expandedSlices=$expandSlice and expandAllSlices=$expandAllSlices',
  ({ expandSlice, expandAllSlices, result }) => {
    const { container } = setup(
      {},
      {
        dashboardState: {
          ...defaultState.dashboardState,
          expandedSlices: { [props.id]: expandSlice },
          expandAllSlices,
        },
      },
    );

    if (result) {
      expect(container.querySelector('.slice_description')).toBeInTheDocument();
    } else {
      expect(
        container.querySelector('.slice_description'),
      ).not.toBeInTheDocument();
    }
  },
);

test('should call refreshChart when SliceHeader calls forceRefresh', () => {
  const { getByText, getByRole } = setup({});
  fireEvent.click(getByRole('button', { name: 'More Options' }));
  fireEvent.click(getByText('Force refresh'));
  expect(refreshChart).toHaveBeenCalled();
});

/* oxlint-disable-next-line jest/no-disabled-tests */
test.skip('should call changeFilter when ChartContainer calls changeFilter', () => {
  const mockChangeFilter = jest.fn();
  const wrapper = setup({ changeFilter: mockChangeFilter }) as any;
  wrapper.instance().changeFilter();
  expect((mockChangeFilter as any).callCount).toBe(1);
});

test('should call exportChart when exportCSV is clicked', async () => {
  const stubbedExportCSV = jest
    .spyOn(exploreUtils, 'exportChart')
    .mockImplementation((() => {}) as any);
  const { findByText, getByRole } = setup(
    {},
    {
      dashboardInfo: {
        ...defaultState.dashboardInfo,
        superset_can_download: true,
      },
    },
  );
  fireEvent.click(getByRole('button', { name: 'More Options' }));
  fireEvent.mouseOver(getByRole('menuitem', { name: 'Download right' }));
  const exportAction = await findByText(
    'Export to .CSV',
    {},
    { timeout: 5000 },
  );
  fireEvent.click(exportAction);
  expect(stubbedExportCSV).toHaveBeenCalledTimes(1);
  expect(stubbedExportCSV).toHaveBeenCalledWith(
    expect.objectContaining({
      formData: expect.objectContaining({
        dashboardId: 111,
      }),
      resultType: 'full',
      resultFormat: 'csv',
    }),
  );
  stubbedExportCSV.mockRestore();
});

test('should call exportChart with row_limit props.maxRows when exportFullCSV is clicked', async () => {
  (global as any).featureFlags = {
    [FeatureFlag.AllowFullCsvExport]: true,
  };
  const stubbedExportCSV = jest
    .spyOn(exploreUtils, 'exportChart')
    .mockImplementation((() => {}) as any);
  const { findByText, getByRole } = setup(
    {},
    {
      dashboardInfo: {
        ...defaultState.dashboardInfo,
        superset_can_download: true,
      },
    },
  );
  fireEvent.click(getByRole('button', { name: 'More Options' }));
  fireEvent.mouseOver(getByRole('menuitem', { name: 'Download right' }));
  const exportAction = await findByText(
    'Export to full .CSV',
    {},
    { timeout: 5000 },
  );
  fireEvent.click(exportAction);
  expect(stubbedExportCSV).toHaveBeenCalledTimes(1);
  expect(stubbedExportCSV).toHaveBeenCalledWith(
    expect.objectContaining({
      formData: expect.objectContaining({
        row_limit: 666,
        dashboardId: 111,
      }),
      resultType: 'full',
      resultFormat: 'csv',
    }),
  );
  stubbedExportCSV.mockRestore();
});

test('should skip streaming export for semantic_view charts above threshold', async () => {
  Object.assign(globalThis, {
    featureFlags: {
      [FeatureFlag.AllowFullCsvExport]: true,
    },
  });
  const stubbedExportCSV = jest
    .spyOn(exploreUtils, 'exportChart')
    .mockResolvedValue(undefined);
  const { findByText, getByRole } = setup(
    {},
    {
      charts: {
        ...defaultState.charts,
        [queryId]: {
          ...defaultState.charts[queryId],
          form_data: {
            ...chartQueries[queryId].form_data,
            datasource: '2__semantic_view',
          },
          queriesResponse: [{ sql_rowcount: 2000 }],
        },
      },
      datasources: {
        ...defaultState.datasources,
        '2__semantic_view': {
          ...mockDatasource['7__table'],
          type: DatasourceType.SemanticView,
        },
      },
      dashboardInfo: {
        ...defaultState.dashboardInfo,
        superset_can_download: true,
        common: {
          conf: {
            SUPERSET_WEBSERVER_TIMEOUT: 0,
            SQL_MAX_ROW: 666,
            CSV_STREAMING_ROW_THRESHOLD: 500,
          },
        },
      },
    },
  );
  fireEvent.click(getByRole('button', { name: 'More Options' }));
  fireEvent.mouseOver(getByRole('menuitem', { name: 'Download right' }));
  const exportAction = await findByText(
    'Export to full .CSV',
    {},
    { timeout: 5000 },
  );
  fireEvent.click(exportAction);
  expect(stubbedExportCSV).toHaveBeenCalledTimes(1);
  expect(stubbedExportCSV).toHaveBeenCalledWith(
    expect.objectContaining({
      resultType: 'full',
      resultFormat: 'csv',
      onStartStreamingExport: null,
    }),
  );
  stubbedExportCSV.mockRestore();
});

test('a streamed CSV export warns about the row limit only once the file is saved', async () => {
  jest.spyOn(redux, 'bindActionCreators').mockRestore();
  const exportChart = jest
    .spyOn(exploreUtils, 'exportChart')
    .mockImplementation(async ({ onStartStreamingExport }) => {
      onStartStreamingExport?.({
        url: '/api/v1/chart/data',
        payload: {} as never,
        exportType: 'csv',
        exportSource: 'chart',
      });
    });
  const addWarningToast = jest.spyOn(toasts, 'addWarningToast');
  const csrf = jest
    .spyOn(SupersetClient, 'getCSRFToken')
    .mockResolvedValue('token');
  const originalFetch = window.fetch;
  window.fetch = jest.fn().mockResolvedValue({
    ok: true,
    headers: { get: () => null },
    body: { getReader: () => ({ read: async () => ({ done: true }) }) },
  });
  URL.createObjectURL = jest.fn(() => 'blob:csv');
  URL.revokeObjectURL = jest.fn();
  const formData = {
    ...chartQueries[queryId].form_data,
    viz_type: VizType.Table,
    row_limit: 150000,
  };
  const { findByText, findByRole, getByRole } = setup(
    {},
    {
      charts: {
        [queryId]: {
          ...chartQueries[queryId],
          form_data: formData,
          queriesResponse: [{ data: [] }, { data: [{ rowcount: 150000 }] }],
        },
      },
      sliceEntities: {
        ...sliceEntities,
        slices: {
          [queryId]: {
            ...sliceEntities.slices[queryId],
            viz_type: VizType.Table,
            form_data: formData,
          },
        },
      },
      dashboardInfo: {
        ...defaultState.dashboardInfo,
        superset_can_download: true,
      },
    },
  );
  fireEvent.click(getByRole('button', { name: 'More Options' }));
  fireEvent.mouseOver(getByRole('menuitem', { name: 'Download right' }));
  fireEvent.click(await findByText('Export to .CSV', {}, { timeout: 5000 }));
  const download = await findByRole('button', { name: 'Download' });
  await waitFor(() => expect(download).toBeEnabled());
  expect(addWarningToast).not.toHaveBeenCalled();
  fireEvent.click(download);
  expect(addWarningToast).toHaveBeenCalledWith(
    expect.stringContaining('limit reached'),
    expect.anything(),
  );
  window.fetch = originalFetch;
  csrf.mockRestore();
  exportChart.mockRestore();
  addWarningToast.mockRestore();
});

test.each([
  [VizType.Table, 150000, true, undefined],
  [VizType.TableAgGrid, 150000, true, 'tree'],
  [VizType.TableAgGrid, 120, false, 'tree'],
])(
  'a %s CSV export reads the total from the count query (total %s, streams: %s)',
  async (vizType, total, streams, queryMode) => {
    const stubbedExportCSV = jest
      .spyOn(exploreUtils, 'exportChart')
      .mockResolvedValue(undefined);
    const formData = {
      ...chartQueries[queryId].form_data,
      viz_type: vizType,
      query_mode: queryMode,
    };
    const { findByText, getByRole } = setup(
      { formData },
      {
        charts: {
          ...defaultState.charts,
          [queryId]: {
            ...defaultState.charts[queryId],
            form_data: formData,
            queriesResponse: [
              { sql_rowcount: 50, data: [] },
              { data: [{ rowcount: total }] },
            ],
          },
        },
        dashboardInfo: {
          ...defaultState.dashboardInfo,
          superset_can_download: true,
        },
      },
    );
    fireEvent.click(getByRole('button', { name: 'More Options' }));
    fireEvent.mouseOver(getByRole('menuitem', { name: 'Download right' }));
    fireEvent.click(await findByText('Export to .CSV', {}, { timeout: 5000 }));
    expect(stubbedExportCSV).toHaveBeenCalledTimes(1);
    expect(
      typeof stubbedExportCSV.mock.calls[0][0].onStartStreamingExport,
    ).toBe(streams ? 'function' : 'object');
    stubbedExportCSV.mockRestore();
  },
);

test('a pivoted CSV export sends the post-processed result under the typed filename', async () => {
  const stubbedExportCSV = jest
    .spyOn(exploreUtils, 'exportChart')
    .mockImplementation((() => {}) as any);
  const { findByTestId, findByText, getByRole } = setup(
    {},
    {
      sliceEntities: {
        ...defaultState.sliceEntities,
        slices: {
          [queryId]: {
            ...defaultState.sliceEntities.slices[queryId],
            viz_type: VizType.PivotTable,
          },
        },
      },
      dashboardInfo: {
        ...defaultState.dashboardInfo,
        superset_can_download: true,
      },
    },
  );
  fireEvent.click(getByRole('button', { name: 'More Options' }));
  fireEvent.mouseOver(getByRole('menuitem', { name: 'Download right' }));
  fireEvent.change(
    await findByTestId('download-filename-input', {}, { timeout: 5000 }),
    { target: { value: 'pivot report' } },
  );
  fireEvent.click(await findByText('Export to Pivoted .CSV'));
  expect(stubbedExportCSV).toHaveBeenCalledWith(
    expect.objectContaining({
      resultType: 'post_processed',
      resultFormat: 'csv',
      filename: 'pivotreport.csv',
    }),
  );
  stubbedExportCSV.mockRestore();
});

test('should call exportChart when exportXLSX is clicked', async () => {
  const stubbedExportXLSX = jest
    .spyOn(exploreUtils, 'exportChart')
    .mockImplementation((() => {}) as any);
  const { findByText, getByRole } = setup(
    {},
    {
      dashboardInfo: {
        ...defaultState.dashboardInfo,
        superset_can_download: true,
      },
    },
  );
  fireEvent.click(getByRole('button', { name: 'More Options' }));
  fireEvent.mouseOver(getByRole('menuitem', { name: 'Download right' }));
  const exportAction = await findByText(
    'Export to Excel',
    {},
    { timeout: 5000 },
  );
  fireEvent.click(exportAction);
  expect(stubbedExportXLSX).toHaveBeenCalledTimes(1);
  expect(stubbedExportXLSX).toHaveBeenCalledWith(
    expect.objectContaining({
      resultType: 'full',
      resultFormat: 'xlsx',
    }),
  );
  stubbedExportXLSX.mockRestore();
});

test('should call exportChart with row_limit props.maxRows when exportFullXLSX is clicked', async () => {
  (global as any).featureFlags = {
    [FeatureFlag.AllowFullCsvExport]: true,
  };
  const stubbedExportXLSX = jest
    .spyOn(exploreUtils, 'exportChart')
    .mockImplementation((() => {}) as any);
  const { findByText, getByRole } = setup(
    {},
    {
      dashboardInfo: {
        ...defaultState.dashboardInfo,
        superset_can_download: true,
      },
    },
  );
  fireEvent.click(getByRole('button', { name: 'More Options' }));
  fireEvent.mouseOver(getByRole('menuitem', { name: 'Download right' }));
  const exportAction = await findByText(
    'Export to full Excel',
    {},
    { timeout: 5000 },
  );
  fireEvent.click(exportAction);
  expect(stubbedExportXLSX).toHaveBeenCalledTimes(1);
  expect(stubbedExportXLSX).toHaveBeenCalledWith(
    expect.objectContaining({
      formData: expect.objectContaining({
        row_limit: 666,
        dashboardId: 111,
      }),
      resultType: 'full',
      resultFormat: 'xlsx',
    }),
  );

  stubbedExportXLSX.mockRestore();
});

test('should re-render when chart becomes visible', () => {
  const { rerender, getByTestId } = setup({ isComponentVisible: false });
  expect(getByTestId('chart-container')).toBeInTheDocument();

  rerender(<Chart {...props} isComponentVisible />);
  expect(getByTestId('chart-container')).toBeInTheDocument();
});

test('should re-render when componentId changes', () => {
  const { rerender, getByTestId } = setup({
    isComponentVisible: true,
    componentId: 'test-1',
  });
  expect(getByTestId('chart-container')).toBeInTheDocument();

  rerender(<Chart {...props} isComponentVisible componentId="test-2" />);
  expect(getByTestId('chart-container')).toBeInTheDocument();
});

test('should re-render when cacheBusterProp changes', () => {
  const { rerender, getByTestId } = setup({
    isComponentVisible: true,
    cacheBusterProp: 'v1',
  });
  expect(getByTestId('chart-container')).toBeInTheDocument();

  rerender(<Chart {...props} isComponentVisible cacheBusterProp="v2" />);
  expect(getByTestId('chart-container')).toBeInTheDocument();
});

const treeFormData = {
  viz_type: VizType.TableAgGrid,
  query_mode: 'tree',
  datasource: '1__table',
  row_limit: 1000,
  levels: [
    {
      key: 'parent',
      name: 'Parent',
      id_column: 'parent',
      columns: ['value'],
      detail_fields: [],
    },
  ],
};

test.each(['permalink', 'table_state'])(
  'the dashboard clears stale %s before Tree paging and sorting',
  source => {
    chartStateConverter.registerChartStateConverter(
      VizType.TableAgGrid,
      convertAgGridStateToOwnState,
    );
    const stale = {
      serverPagination: true,
      pageSize: 100,
      currentPage: 2,
      sortModel: [{ colId: 'parent', sort: 'desc' }],
    };
    const formData = {
      ...treeFormData,
      datasource: props.formData.datasource,
      ...(source === 'table_state' ? { table_state: stale } : {}),
    };
    const initial = {
      ...defaultState,
      charts: {
        ...chartQueries,
        [queryId]: {
          ...chartQueries[queryId],
          form_data: formData,
          latestQueryFormData: formData,
        },
      },
      sliceEntities: {
        ...defaultState.sliceEntities,
        slices: {
          [queryId]: {
            ...defaultState.sliceEntities.slices[queryId],
            viz_type: VizType.TableAgGrid,
            form_data: formData,
          },
        },
      },
      dashboardState: {
        ...defaultState.dashboardState,
        ...(source === 'permalink'
          ? { chartStates: { [queryId]: { state: stale } } }
          : {}),
      },
    };
    const store = configureStore({
      reducer: reducerIndex,
      preloadedState: initial as never,
      middleware: getDefaultMiddleware =>
        getDefaultMiddleware({
          serializableCheck: false,
          immutableCheck: false,
        }),
    });
    render(<Chart {...props} isComponentVisible />, { store, useRouter: true });
    expect(
      (capturedChartContainerProps.ownState as { pageSize: number }).pageSize,
    ).toBe(100);
    act(() => {
      (
        capturedChartContainerProps.onChartStateChange as (
          state: Record<string, unknown>,
        ) => void
      )({});
    });
    expect(
      store.getState().dashboardState.chartStates?.[queryId].state,
    ).toEqual({});
    act(() => {
      store.dispatch(
        updateDataMask(queryId, {
          ownState: {
            pageSize: 20,
            currentPage: 0,
            sortBy: [{ id: 'value', key: 'value', desc: true }],
          },
        }),
      );
    });
    const [query] = buildTreeQuery(formData, {
      ownState: capturedChartContainerProps.ownState as TreeTableOwnState,
    }).queries;
    expect(query.row_limit).toBe(20);
    expect(query.orderby?.[0]).toEqual(['value', false]);
  },
);

test('should handle chart state conversion when converter exists', () => {
  const mockChartState = { sortColumn: 'column1', sortOrder: 'asc' };
  const mockConvertedState = { sort: [{ columnId: 'column1', order: 'asc' }] };

  jest
    .spyOn(chartStateConverter, 'hasChartStateConverter')
    .mockReturnValue(true);
  jest
    .spyOn(chartStateConverter, 'convertChartStateToOwnState')
    .mockReturnValue(mockConvertedState);

  const { getByTestId } = setup(
    {},
    {
      ...defaultState,
      dashboardState: {
        ...defaultState.dashboardState,
        chartStates: {
          [queryId]: { state: mockChartState },
        },
      },
    },
  );

  expect(getByTestId('chart-container')).toBeInTheDocument();
  expect(chartStateConverter.hasChartStateConverter).toHaveBeenCalledWith(
    VizType.Table,
  );
});

test('should fallback to formData state when runtime state not available', () => {
  const mockFormDataState = { sortColumn: 'column2', sortOrder: 'desc' };
  const mockConvertedState = { sort: [{ columnId: 'column2', order: 'desc' }] };

  jest
    .spyOn(chartStateConverter, 'hasChartStateConverter')
    .mockReturnValue(true);
  jest
    .spyOn(chartStateConverter, 'convertChartStateToOwnState')
    .mockReturnValue(mockConvertedState);

  const { getByTestId } = setup(
    {},
    {
      ...defaultState,
      charts: {
        ...defaultState.charts,
        [queryId]: {
          ...defaultState.charts[queryId],
          form_data: {
            ...defaultState.charts[queryId].form_data,
            table_state: mockFormDataState,
          },
        },
      },
    },
  );

  expect(getByTestId('chart-container')).toBeInTheDocument();
});

test('chart height is reduced on first render in expanded state (guards against useEffect regression)', () => {
  const DESCRIPTION_HEIGHT = 60;
  const CHART_HEIGHT = 300;
  // Matches the DEFAULT_HEADER_HEIGHT constant in Chart.tsx.
  const DEFAULT_HEADER_HEIGHT = 22;

  // Stabilise getHeaderHeight(): emotion injects margin-bottom CSS during
  // React's commit phase, so getComputedStyle returns different values in
  // initial renders vs re-renders. Mock it to always return empty so
  // getHeaderHeight() consistently falls back to DEFAULT_HEADER_HEIGHT.
  const getComputedStyleSpy = jest
    .spyOn(window, 'getComputedStyle')
    .mockReturnValue({
      getPropertyValue: () => '',
    } as unknown as CSSStyleDeclaration);

  // JSDOM doesn't compute layout, so mock offsetHeight to simulate a real
  // description element with height.
  const offsetHeightSpy = jest
    .spyOn(HTMLElement.prototype, 'offsetHeight', 'get')
    .mockImplementation(function (this: HTMLElement) {
      return this.classList.contains('slice_description')
        ? DESCRIPTION_HEIGHT
        : 0;
    });

  // Suppress all passive effects to simulate the first-paint moment — the
  // point at which the original useEffect bug caused clipping. useLayoutEffect
  // (the fix) runs synchronously before paint and is intentionally NOT mocked
  // here. If the implementation were reverted to useEffect, this spy would
  // prevent the height measurement and the assertion below would fail.
  const useEffectSpy = jest
    .spyOn(global.React, 'useEffect')
    .mockImplementation(() => {});

  const { container } = setup(
    { height: CHART_HEIGHT },
    {
      charts: {
        ...defaultState.charts,
        [queryId]: {
          ...defaultState.charts[queryId],
          // ChartOverlay renders with an inline height style when loading —
          // this is the observable proxy for getChartHeight() without real layout.
          chartStatus: 'loading',
        },
      },
      dashboardState: {
        ...defaultState.dashboardState,
        expandedSlices: { [queryId]: true },
      },
    },
  );

  const chartHeight = parseInt(
    container.querySelector<HTMLDivElement>('.dashboard-chart > div[style]')!
      .style.height,
    10,
  );

  // useLayoutEffect must have measured and applied descriptionHeight
  // synchronously. If useEffect were used instead, descriptionHeight would
  // still be 0 here (suppressed by useEffectSpy) and chartHeight would equal
  // CHART_HEIGHT - DEFAULT_HEADER_HEIGHT rather than the value below.
  expect(chartHeight).toBe(
    CHART_HEIGHT - DEFAULT_HEADER_HEIGHT - DESCRIPTION_HEIGHT,
  );

  useEffectSpy.mockRestore();
  getComputedStyleSpy.mockRestore();
  offsetHeightSpy.mockRestore();
});

test('should not show a close button on chart error banners', () => {
  const { queryByRole } = setup(
    {},
    {
      ...defaultState,
      charts: {
        ...defaultState.charts,
        [queryId]: {
          ...defaultState.charts[queryId],
          chartStatus: 'failed',
          chartAlert: 'Something went wrong',
          queriesResponse: [
            {
              message: 'Something went wrong',
              errors: [],
            },
          ],
        },
      },
    },
  );

  expect(queryByRole('button', { name: /close/i })).not.toBeInTheDocument();
});

test('should handle chart state when no converter exists', () => {
  jest
    .spyOn(chartStateConverter, 'hasChartStateConverter')
    .mockReturnValue(false);
  jest.spyOn(chartStateConverter, 'convertChartStateToOwnState');

  const { getByTestId } = setup(
    {},
    {
      ...defaultState,
      dashboardState: {
        ...defaultState.dashboardState,
        chartStates: {
          [queryId]: { state: { someState: 'value' } },
        },
      },
    },
  );

  expect(getByTestId('chart-container')).toBeInTheDocument();
  expect(
    chartStateConverter.convertChartStateToOwnState,
  ).not.toHaveBeenCalled();
});

test('should merge base ownState with converted chart state', () => {
  const baseOwnState = { existingProp: 'value' };
  const mockChartState = { sortColumn: 'column1', sortOrder: 'asc' };
  const mockConvertedState = { sort: [{ columnId: 'column1', order: 'asc' }] };

  jest
    .spyOn(chartStateConverter, 'hasChartStateConverter')
    .mockReturnValue(true);
  jest
    .spyOn(chartStateConverter, 'convertChartStateToOwnState')
    .mockReturnValue(mockConvertedState);

  const { getByTestId } = setup(
    {},
    {
      ...defaultState,
      dataMask: {
        [queryId]: {
          ownState: baseOwnState,
        },
      },
      dashboardState: {
        ...defaultState.dashboardState,
        chartStates: {
          [queryId]: { state: mockChartState },
        },
      },
    },
  );

  expect(getByTestId('chart-container')).toBeInTheDocument();
});

test('should pass filterState from dataMask to ChartContainer', () => {
  const mockFilterState = { value: ['bar'], selectedValues: ['bar'] };

  setup(
    {},
    {
      ...defaultState,
      dataMask: {
        [queryId]: {
          filterState: mockFilterState,
        },
      },
    },
  );

  expect(capturedChartContainerProps).toHaveProperty(
    'filterState',
    mockFilterState,
  );
});

test('should pass chartStackTrace to ChartContainer so dashboard chart errors stay expandable', () => {
  // Regression guard for #31858: the dashboard chart wrapper stopped forwarding
  // the stack trace, so failed charts rendered a flat error with no "See more"
  // affordance while the same error in Explore stayed expandable.
  const stackTrace = 'Traceback (most recent call last): ValueError: boom';

  setup(
    {},
    {
      ...defaultState,
      charts: {
        ...defaultState.charts,
        [queryId]: {
          ...defaultState.charts[queryId],
          chartStatus: 'failed',
          chartAlert: 'Something went wrong',
          chartStackTrace: stackTrace,
        },
      },
    },
  );

  expect(capturedChartContainerProps).toHaveProperty(
    'chartStackTrace',
    stackTrace,
  );
});

function installResizeObserverMock() {
  const observeMock = jest.fn();
  const disconnectMock = jest.fn();
  let observerCallback: ResizeObserverCallback | undefined;
  const mockResizeObserver = jest.fn().mockImplementation(callback => {
    observerCallback = callback;
    return { observe: observeMock, disconnect: disconnectMock };
  });
  global.ResizeObserver = mockResizeObserver as any;

  const getComputedStyleSpy = jest
    .spyOn(window, 'getComputedStyle')
    .mockReturnValue({
      getPropertyValue: () => '',
    } as unknown as CSSStyleDeclaration);

  return {
    observeMock,
    getObserverCallback: () => observerCallback,
    restore: () => {
      delete (global as any).ResizeObserver;
      getComputedStyleSpy.mockRestore();
    },
  };
}

test('A chart description configured to start expanded is visible after initial render', () => {
  const { observeMock, restore } = installResizeObserverMock();
  try {
    const { container } = setup(
      {},
      {
        dashboardState: {
          ...defaultState.dashboardState,
          expandedSlices: { [queryId]: true },
        },
      },
    );
    expect(container.querySelector('.slice_description')).toBeInTheDocument();
    expect(observeMock).toHaveBeenCalled();
  } finally {
    restore();
  }
});

test('The description height is correctly updated after asynchronous markdown rendering completes', () => {
  const { getObserverCallback, restore } = installResizeObserverMock();
  try {
    const { container } = setup(
      { height: 300 },
      {
        charts: {
          ...defaultState.charts,
          [queryId]: {
            ...defaultState.charts[queryId],
            chartStatus: 'loading',
          },
        },
        dashboardState: {
          ...defaultState.dashboardState,
          expandedSlices: { [queryId]: true },
        },
      },
    );

    const descriptionEl = container.querySelector(
      '.slice_description',
    ) as HTMLElement;
    expect(descriptionEl).toBeInTheDocument();

    const observerCallback = getObserverCallback();
    if (observerCallback) {
      Object.defineProperty(descriptionEl, 'offsetHeight', {
        value: 100,
        configurable: true,
      });
      act(() => {
        observerCallback(
          [{ target: descriptionEl } as unknown as ResizeObserverEntry],
          {} as ResizeObserver,
        );
      });
    }

    const chartHeight = parseInt(
      container.querySelector<HTMLDivElement>('.dashboard-chart > div[style]')!
        .style.height,
      10,
    );
    expect(chartHeight).toBe(300 - 22 - 100);
  } finally {
    restore();
  }
});

test('The ResizeObserver callback updates the measured height', () => {
  const { getObserverCallback, restore } = installResizeObserverMock();
  try {
    const { container } = setup(
      { height: 400 },
      {
        charts: {
          ...defaultState.charts,
          [queryId]: {
            ...defaultState.charts[queryId],
            chartStatus: 'loading',
          },
        },
        dashboardState: {
          ...defaultState.dashboardState,
          expandedSlices: { [queryId]: true },
        },
      },
    );

    const descriptionEl = container.querySelector(
      '.slice_description',
    ) as HTMLElement;
    expect(descriptionEl).toBeInTheDocument();

    const observerCallback = getObserverCallback();
    if (observerCallback) {
      Object.defineProperty(descriptionEl, 'offsetHeight', {
        value: 200,
        configurable: true,
      });
      act(() => {
        observerCallback(
          [{ target: descriptionEl } as unknown as ResizeObserverEntry],
          {} as ResizeObserver,
        );
      });
    }

    const chartHeight = parseInt(
      container.querySelector<HTMLDivElement>('.dashboard-chart > div[style]')!
        .style.height,
      10,
    );
    expect(chartHeight).toBe(400 - 22 - 200);
  } finally {
    restore();
  }
});

test('Existing expand/collapse behavior continues to work', () => {
  const { restore } = installResizeObserverMock();
  try {
    const collapsedSetup = setup(
      {},
      {
        dashboardState: {
          ...defaultState.dashboardState,
          expandedSlices: { [queryId]: false },
        },
      },
    );
    expect(
      collapsedSetup.container.querySelector('.slice_description'),
    ).not.toBeInTheDocument();

    const expandedSetup = setup(
      {},
      {
        dashboardState: {
          ...defaultState.dashboardState,
          expandedSlices: { [queryId]: true },
        },
      },
    );
    expect(
      expandedSetup.container.querySelector('.slice_description'),
    ).toBeInTheDocument();
  } finally {
    restore();
  }
});

test('a hidden chart does not adopt a prop update, and adopts it once revealed', () => {
  const { rerender } = setup({ isComponentVisible: false, isInView: false });
  expect(capturedChartContainerProps.isInView).toBe(false);

  // The parent passes an updated prop while the chart is still hidden: the
  // memoized export bails out, so the prop update never reaches
  // ChartContainer while the tab is hidden. Store-driven updates (such as a
  // query trigger read via useSelector) are not gated by this memo.
  rerender(<Chart {...props} isComponentVisible={false} isInView />);
  expect(capturedChartContainerProps.isInView).toBe(false);

  // Revealing the tab lets the chart re-render and adopt the pending update.
  rerender(<Chart {...props} isComponentVisible isInView />);
  expect(capturedChartContainerProps.isInView).toBe(true);
});

test('merges only the current chart labels into the ChartContainer verbose map', () => {
  const datasourceId = chartQueries[queryId].form_data.datasource;
  const datasource = {
    ...mockDatasource['7__table'],
    verbose_map: undefined,
    chart_display_labels: {
      [queryId]: { country_name: 'Country', sum__num: 'Population' },
      [queryId + 1]: { other_column: 'Other chart' },
    },
  };
  setup({}, { datasources: { [datasourceId]: datasource } });

  expect(capturedChartContainerProps.datasource).toEqual({
    ...datasource,
    verbose_map: { country_name: 'Country', sum__num: 'Population' },
  });
  expect(datasource.verbose_map).toBeUndefined();
  expect(capturedChartContainerProps.formData).toEqual(
    expect.objectContaining({ datasource: datasourceId }),
  );
});

test('keeps the merged datasource reference when a labelled chart rerenders', () => {
  const datasourceId = chartQueries[queryId].form_data.datasource;
  const datasource = {
    ...mockDatasource['7__table'],
    verbose_map: undefined,
    chart_display_labels: {
      [queryId]: { country_name: 'Country' },
    },
  };
  const { rerender } = setup(
    { isComponentVisible: true, isInView: false },
    { datasources: { [datasourceId]: datasource } },
  );
  const mergedDatasource = capturedChartContainerProps.datasource;
  expect(mergedDatasource).not.toBe(datasource);
  expect(mergedDatasource).toEqual({
    ...datasource,
    verbose_map: { country_name: 'Country' },
  });

  rerender(<Chart {...props} isComponentVisible isInView />);

  expect(capturedChartContainerProps.isInView).toBe(true);
  expect(capturedChartContainerProps.datasource).toBe(mergedDatasource);
});

test('preserves the datasource reference when no chart display labels are present', () => {
  setup();
  expect(capturedChartContainerProps.datasource).toBe(
    mockDatasource['7__table'],
  );
});

test('passes the form data of the last request to ChartContainer next to the current form data', () => {
  // With deferred data a chart off screen starts no new query, so the form
  // data of the request in flight lags behind the current one. A chart kept on
  // screen draws that request's response with the form data it was sent with.
  const chart = defaultState.charts[queryId];
  const queriedFormData = { ...chart.form_data, groupby: ['country'] };
  setup(
    {},
    {
      charts: {
        ...defaultState.charts,
        [queryId]: {
          ...chart,
          form_data: { ...chart.form_data, groupby: ['region'] },
          latestQueryFormData: queriedFormData,
        },
      },
    },
  );

  expect(capturedChartContainerProps.latestQueryFormData).toBe(queriedFormData);
  expect(capturedChartContainerProps.formData).toEqual(
    expect.objectContaining({ groupby: ['region'] }),
  );
});

const stateWithCrossFilterScope = (chartsInScope?: number[]) => ({
  ...defaultState,
  dashboardInfo: {
    ...defaultState.dashboardInfo,
    crossFiltersEnabled: true,
    metadata: chartsInScope
      ? {
          chart_configuration: {
            [queryId]: {
              id: queryId,
              crossFilters: { scope: 'global', chartsInScope },
            },
          },
        }
      : {},
  },
});

test('keeps cross-filter rendering on but reports no targets when the chart cross-filter scope targets no other chart', () => {
  // emitCrossFilters drives plugin rendering (e.g. Table V2's numbered column
  // and cell truncation), so it must keep following the dashboard setting.
  setup({}, stateWithCrossFilterScope([]));
  expect(capturedChartContainerProps.emitCrossFilters).toBe(true);
  expect(capturedChartContainerProps.hasCrossFilterTargets).toBe(false);

  setup({}, stateWithCrossFilterScope([queryId]));
  expect(capturedChartContainerProps.emitCrossFilters).toBe(true);
  expect(capturedChartContainerProps.hasCrossFilterTargets).toBe(false);
});

test('reports cross-filter targets when the chart cross-filter scope targets another chart', () => {
  setup({}, stateWithCrossFilterScope([queryId + 1]));
  expect(capturedChartContainerProps.emitCrossFilters).toBe(true);
  expect(capturedChartContainerProps.hasCrossFilterTargets).toBe(true);
});

test('reports cross-filter targets when the chart has no cross-filter configuration', () => {
  setup({}, stateWithCrossFilterScope());
  expect(capturedChartContainerProps.emitCrossFilters).toBe(true);
  expect(capturedChartContainerProps.hasCrossFilterTargets).toBe(true);
});

test('does not emit cross-filters when cross-filtering is disabled on the dashboard', () => {
  setup({}, defaultState);
  expect(capturedChartContainerProps.emitCrossFilters).toBe(false);
});

test('dashboard Chart omits SQL cross-filter using the emitter datasource in Redux', () => {
  setup(
    {},
    {
      charts: {
        ...chartQueries,
        999: { form_data: { datasource: '12__table' } },
        [queryId]: {
          ...chartQueries[queryId],
          form_data: {
            ...chartQueries[queryId].form_data,
            datasource: '3__semantic_view',
            semantic_selection_version: 'cube-member-id-v1',
          },
        },
      },
      dataMask: {
        999: {
          id: '999',
          filterState: { value: ['US'] },
          extraFormData: {
            filters: [{ col: 'country', op: 'IN', val: ['US'] }],
          },
        },
      },
      nativeFilters: { filters: {} },
      dashboardState: { sliceIds: [queryId, 999] },
    },
  );
  const formData = capturedChartContainerProps.formData as TableChartFormData;
  expect(formData.extra_form_data?.filters ?? []).toEqual([]);
  expect(formData.semantic_selection_version).toBe('cube-member-id-v1');
});
test.each([
  [
    { rowcount: 10, total_rowcount: 40 },
    true,
    'the first 10 of 40 rows',
    undefined,
  ],
  [
    { rowcount: 10 },
    true,
    'the first 10 rows, and there may be more',
    undefined,
  ],
  [{ rowcount: 8, total_rowcount: 8 }, true, null, undefined],
  // the download reason dialog was canceled, so there is no file
  [{ rowcount: 10 }, false, null, undefined],
  // a Tree count is of parent rows, not of the rows in the file
  [{ rowcount: 10 }, true, null, 'tree'],
])(
  'warns when a CSV download is cut at the row limit: %o, downloaded: %s',
  async (count, downloaded, text, queryMode: string | undefined) => {
    // earlier tests in this file leave the action binding mocked
    jest.spyOn(redux, 'bindActionCreators').mockRestore();
    const exportChart = jest
      .spyOn(exploreUtils, 'exportChart')
      .mockImplementation(async ({ onDownloadStart }) => {
        if (downloaded) onDownloadStart?.();
      });
    const addWarningToast = jest.spyOn(toasts, 'addWarningToast');
    const formData = {
      ...chartQueries[queryId].form_data,
      viz_type: queryMode ? VizType.TableAgGrid : VizType.Table,
      query_mode: queryMode,
      server_pagination: true,
      row_limit: 10,
    };
    const { findByText, getByRole } = setup(
      {},
      {
        charts: {
          [queryId]: {
            ...chartQueries[queryId],
            form_data: formData,
            queriesResponse: [{ data: [] }, { data: [count] }],
          },
        },
        sliceEntities: {
          ...sliceEntities,
          slices: {
            [queryId]: {
              ...sliceEntities.slices[queryId],
              viz_type: VizType.Table,
              form_data: formData,
            },
          },
        },
        dashboardInfo: {
          ...defaultState.dashboardInfo,
          superset_can_download: true,
        },
      },
    );
    fireEvent.click(getByRole('button', { name: 'More Options' }));
    fireEvent.mouseOver(getByRole('menuitem', { name: 'Download right' }));
    fireEvent.click(await findByText('Export to .CSV', {}, { timeout: 5000 }));
    await waitFor(() => expect(exportChart).toHaveBeenCalled());
    if (text) {
      expect(addWarningToast).toHaveBeenCalledWith(
        expect.stringContaining(text),
        expect.anything(),
      );
    } else {
      expect(addWarningToast).not.toHaveBeenCalled();
    }
    exportChart.mockRestore();
    addWarningToast.mockRestore();
  },
);

test.each([
  [false, 0],
  [true, 1],
])(
  'header filters in the file but not in the count skip the row limit warning: paginated %s',
  async (serverPagination, warnings) => {
    // earlier tests in this file leave these mocked
    jest.spyOn(redux, 'bindActionCreators').mockRestore();
    jest
      .spyOn(chartStateConverter, 'convertChartStateToOwnState')
      .mockRestore();
    chartStateConverter.registerChartStateConverter(
      VizType.TableAgGrid,
      convertAgGridStateToOwnState,
    );
    const exportChart = jest
      .spyOn(exploreUtils, 'exportChart')
      .mockImplementation(async ({ onDownloadStart }) => onDownloadStart?.());
    const addWarningToast = jest.spyOn(toasts, 'addWarningToast');
    const removeToast = jest.spyOn(toasts, 'removeToast');
    const filterModel = {
      name: { filterType: 'text', type: 'equals', filter: 'a' },
    };
    const formData = {
      ...chartQueries[queryId].form_data,
      viz_type: VizType.TableAgGrid,
      server_pagination: serverPagination,
      row_limit: 10,
    };
    const { findByText, getByRole } = setup(
      {},
      {
        charts: {
          [queryId]: {
            ...chartQueries[queryId],
            form_data: formData,
            queriesResponse: [{ data: [], rowcount: 10 }],
          },
        },
        sliceEntities: {
          ...sliceEntities,
          slices: {
            [queryId]: {
              ...sliceEntities.slices[queryId],
              viz_type: VizType.TableAgGrid,
              form_data: formData,
            },
          },
        },
        dashboardState: {
          ...defaultState.dashboardState,
          chartStates: {
            [queryId]: { state: { serverPagination, filterModel } },
          },
        },
        dashboardInfo: {
          ...defaultState.dashboardInfo,
          superset_can_download: true,
        },
      },
    );
    fireEvent.click(getByRole('button', { name: 'More Options' }));
    fireEvent.mouseOver(getByRole('menuitem', { name: 'Download right' }));
    fireEvent.click(await findByText('Export to .CSV', {}, { timeout: 5000 }));
    // both progress notices are gone, so any warning has been shown
    await waitFor(() => expect(removeToast).toHaveBeenCalledTimes(2));
    expect(exportChart).toHaveBeenCalledWith(
      expect.objectContaining({
        ownState: expect.objectContaining({ agGridFilterModel: filterModel }),
      }),
    );
    expect(addWarningToast).toHaveBeenCalledTimes(warnings);
    exportChart.mockRestore();
    addWarningToast.mockRestore();
    removeToast.mockRestore();
  },
);

test.each([
  // the dashboard's count may be older than the export, so it is not used
  [1, 3000, 'the first 1 of 2 rows'],
  [500, 3000, 'the first 1 of 2 rows'],
  // the query filled the PDF row limit, so there is no total to quote
  [500, 2, 'the first 1 rows, and there may be more'],
])(
  'builds a paginated table PDF from all the rows of its query and warns when cut (old count %s, row limit %s)',
  async (oldCount, maxRows, warning) => {
    // earlier tests in this file leave the action binding mocked
    jest.spyOn(redux, 'bindActionCreators').mockRestore();
    const exportChart = jest
      .spyOn(exploreUtils, 'exportChart')
      .mockImplementation((async ({ onResponseBlob }: any) => {
        const body = JSON.stringify({
          result: [
            {
              colnames: ['state', '%sum'],
              coltypes: [1, 0],
              data: [
                { state: 'CA', '%sum': 0.25 },
                { state: 'off screen', '%sum': 0.75 },
              ],
            },
            { colnames: ['%sum'], coltypes: [0], data: [{ '%sum': 1 }] },
          ],
        });
        // jsdom's Blob has no text()
        await onResponseBlob({ text: async () => body });
      }) as any);
    const save = jest.fn();
    const build = jest
      .spyOn(tableToPdf, 'buildTablePdfWithin')
      .mockReturnValue({ doc: { save }, shownRows: 1, shownColumns: 2 } as any);
    const addWarningToast = jest.spyOn(toasts, 'addWarningToast');
    const formData = {
      ...chartQueries[queryId].form_data,
      viz_type: VizType.Table,
      server_pagination: true,
      show_totals: true,
      metrics: [],
      percent_metrics: ['sum'],
      row_limit: 5000,
      adhoc_filters: [],
    };
    const { findByText, getByRole } = setup(
      {},
      {
        charts: {
          [queryId]: {
            ...chartQueries[queryId],
            form_data: formData,
            queriesResponse: [{ data: [] }, { data: [{ rowcount: oldCount }] }],
          },
        },
        sliceEntities: {
          ...sliceEntities,
          slices: {
            [queryId]: {
              ...sliceEntities.slices[queryId],
              viz_type: VizType.Table,
              form_data: formData,
            },
          },
        },
        dataMask: { [queryId]: { ownState: { currentPage: 1, pageSize: 1 } } },
        dashboardInfo: {
          ...defaultState.dashboardInfo,
          superset_can_download: true,
          common: {
            ...defaultState.dashboardInfo.common,
            conf: {
              ...defaultState.dashboardInfo.common?.conf,
              // below the chart's row limit, so it is what the query asks for
              TABLE_PDF_EXPORT_MAX_ROWS: maxRows,
            },
          },
        },
      },
    );
    fireEvent.click(getByRole('button', { name: 'More Options' }));
    fireEvent.mouseOver(getByRole('menuitem', { name: 'Download right' }));
    fireEvent.click(await findByText('Export as PDF', {}, { timeout: 5000 }));
    await waitFor(() => expect(exportChart).toHaveBeenCalled());
    await exportChart.mock.results[0].value;
    expect(save).toHaveBeenCalled();

    const [request] = exportChart.mock.calls[0] as any;
    expect(request).toMatchObject({
      resultType: 'results',
      resultFormat: 'json',
      formData: { row_limit: maxRows, dashboardId: 111 },
    });
    // the page on screen is the second one, the export starts from the first row
    expect(
      buildTableQuery(
        { ...request.formData, result_type: 'results', result_format: 'json' },
        {
          ownState: request.ownState,
          hooks: { setCachedChanges() {}, setDataMask() {} },
        },
      ).queries[0],
    ).toMatchObject({ row_offset: 0, row_limit: maxRows });
    const [[table, , totalRows]] = build.mock.calls;
    expect(table.rows.map(row => row[0])).toEqual(['CA', 'off screen']);
    expect(table.footerRows).toEqual([
      ['Summary', expect.stringContaining('%')],
    ]);
    expect(totalRows).toBe(2);
    expect(addWarningToast).toHaveBeenCalledWith(
      expect.stringContaining(warning),
      expect.anything(),
    );
    exportChart.mockRestore();
    build.mockRestore();
    addWarningToast.mockRestore();
  },
);

test.each([
  [null, 0],
  ['audit', 1],
])(
  'asks for a download reason before the PDF fetches rows (%s)',
  async (reason, fetches) => {
    jest.spyOn(redux, 'bindActionCreators').mockRestore();
    jest
      .spyOn(downloadReason, 'isDownloadReasonRequired')
      .mockReturnValue(true);
    const ask = jest
      .spyOn(downloadReason, 'requestDownloadReason')
      .mockResolvedValue(reason);
    const exportChart = jest
      .spyOn(exploreUtils, 'exportChart')
      .mockResolvedValue(undefined);
    exportChart.mockClear();
    const formData = {
      ...chartQueries[queryId].form_data,
      viz_type: VizType.Table,
      server_pagination: true,
      show_totals: true,
      metrics: ['sum'],
      row_limit: 5000,
      adhoc_filters: [],
    };
    const { findByText, getByRole } = setup(
      {},
      {
        charts: {
          [queryId]: {
            ...chartQueries[queryId],
            form_data: formData,
            queriesResponse: [{ data: [] }, { data: [{ rowcount: 40 }] }],
          },
        },
        sliceEntities: {
          ...sliceEntities,
          slices: {
            [queryId]: {
              ...sliceEntities.slices[queryId],
              viz_type: VizType.Table,
              form_data: formData,
            },
          },
        },
        dataMask: { [queryId]: { ownState: { currentPage: 1, pageSize: 1 } } },
        dashboardInfo: {
          ...defaultState.dashboardInfo,
          superset_can_download: true,
          common: {
            ...defaultState.dashboardInfo.common,
            conf: {
              ...defaultState.dashboardInfo.common?.conf,
              // below the chart's row limit, so it is what the query asks for
              TABLE_PDF_EXPORT_MAX_ROWS: 3000,
            },
          },
        },
      },
    );
    fireEvent.click(getByRole('button', { name: 'More Options' }));
    fireEvent.mouseOver(getByRole('menuitem', { name: 'Download right' }));
    fireEvent.click(await findByText('Export as PDF', {}, { timeout: 5000 }));
    await waitFor(() => expect(ask).toHaveBeenCalled());
    await waitFor(() => expect(exportChart).toHaveBeenCalledTimes(fetches));
    jest.mocked(downloadReason.isDownloadReasonRequired).mockRestore();
  },
);

test('falls back to the on-screen export when the rows cannot be drawn', async () => {
  jest.spyOn(redux, 'bindActionCreators').mockRestore();
  const exportChart = jest
    .spyOn(exploreUtils, 'exportChart')
    .mockImplementation((async ({ onResponseBlob }: any) => {
      const body = JSON.stringify({
        result: [
          {
            colnames: ['state'],
            coltypes: [1],
            data: [{ state: 'CA' }, { state: '北京' }],
          },
        ],
      });
      await onResponseBlob({ text: async () => body });
    }) as any);
  const build = jest.spyOn(tableToPdf, 'buildTablePdfWithin');
  const screenExport = jest.fn().mockResolvedValue(undefined);
  const screenPDF = jest
    .spyOn(downloadAsPdf, 'default')
    .mockReturnValue(screenExport);
  const addWarningToast = jest.spyOn(toasts, 'addWarningToast');
  const formData = {
    ...chartQueries[queryId].form_data,
    viz_type: VizType.Table,
    server_pagination: true,
    row_limit: 5000,
    adhoc_filters: [],
  };
  const { findByText, getByRole } = setup(
    {},
    {
      charts: {
        [queryId]: {
          ...chartQueries[queryId],
          form_data: formData,
          queriesResponse: [{ data: [] }, { data: [{ rowcount: 2 }] }],
        },
      },
      sliceEntities: {
        ...sliceEntities,
        slices: {
          [queryId]: {
            ...sliceEntities.slices[queryId],
            viz_type: VizType.Table,
            form_data: formData,
          },
        },
      },
      dashboardInfo: {
        ...defaultState.dashboardInfo,
        superset_can_download: true,
      },
    },
  );
  fireEvent.click(getByRole('button', { name: 'More Options' }));
  fireEvent.mouseOver(getByRole('menuitem', { name: 'Download right' }));
  fireEvent.click(await findByText('Export as PDF', {}, { timeout: 5000 }));
  await waitFor(() => expect(exportChart).toHaveBeenCalled());
  await exportChart.mock.results[0].value;
  expect(build).not.toHaveBeenCalled();
  await waitFor(() => expect(screenExport).toHaveBeenCalledTimes(1));
  expect(addWarningToast).toHaveBeenCalledWith(
    expect.stringContaining('cannot be drawn as PDF text'),
  );
  exportChart.mockRestore();
  build.mockRestore();
  screenPDF.mockRestore();
  addWarningToast.mockRestore();
});
