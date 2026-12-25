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

import { useState } from 'react';
import fetchMock from 'fetch-mock';
import { omit, omitBy } from 'lodash-es';
import {
  buildQueryObject,
  FeatureFlag,
  QueryData,
  QueryFormData,
  QueryObject,
} from '@superset-ui/core';
import {
  act,
  render,
  screen,
  userEvent,
  waitFor,
  within,
} from 'spec/helpers/testing-library';
import chartQueries, { sliceId } from 'spec/fixtures/mockChartQueries';
import mockState from 'spec/fixtures/mockState';
import * as copyUtils from 'src/utils/copy';
import { setupAGGridModules } from '@superset-ui/core/components/ThemedAgGridReact';
import { DashboardPageIdContext } from 'src/dashboard/containers/DashboardPage';
import * as chartActions from '../chartAction';
import * as contextMenu from '../ChartContextMenu/useContextMenu';
import * as resultsTableView from './useResultsTableView';
import DrillByModal, { DrillByModalProps } from './DrillByModal';
import { FilterMetadata } from 'src/utils/exportFilterMetadata';

setupAGGridModules();

// Mock the isEmbedded function
jest.mock('src/dashboard/util/isEmbedded', () => ({
  isEmbedded: jest.fn(() => false),
}));

jest.mock('src/explore/exploreUtils', () => {
  const actual = jest.requireActual('src/explore/exploreUtils');
  return {
    ...actual,
    exportChart: jest.fn(),
  };
});

// eslint-disable-next-line @typescript-eslint/no-var-requires
const { exportChart: exportChartMock } = jest.requireMock(
  'src/explore/exploreUtils',
) as { exportChart: jest.Mock };

const CHART_DATA_ENDPOINT = 'glob:*/api/v1/chart/data*';
const FORM_DATA_KEY_ENDPOINT = 'glob:*/api/v1/explore/form_data';

const { form_data: formData } = chartQueries[sliceId];
const { slice_name: chartName } = formData;
const drillByModalState = {
  ...mockState,
  dashboardLayout: {
    past: [],
    present: {
      CHART_ID: {
        id: 'CHART_ID',
        meta: {
          chartId: formData.slice_id,
          sliceName: chartName,
        },
      },
    },
    future: [],
  },
};
const dataset = {
  changed_on_humanized: '01-01-2001',
  created_on_humanized: '01-01-2001',
  description: 'desc',
  table_name: 'my_dataset',
  editors: [{ id: 1, label: 'Sarah Connor', type: 1 }],
  columns: [
    {
      column_name: 'gender',
      verbose_name: null,
    },
    {
      column_name: 'name',
      verbose_name: null,
    },
  ],
  verbose_map: {},
};

const renderModal = async (
  modalProps: Partial<DrillByModalProps> = {},
  overrideState: Record<string, any> = {},
) => {
  const DrillByModalWrapper = () => {
    const [showModal, setShowModal] = useState(false);

    return (
      <DashboardPageIdContext.Provider value="1">
        <button type="button" onClick={() => setShowModal(true)}>
          Show modal
        </button>
        {showModal && (
          <DrillByModal
            formData={formData}
            onHideModal={() => setShowModal(false)}
            dataset={dataset}
            drillByConfig={{ groupbyFieldName: 'groupby', filters: [] }}
            canDownload
            {...modalProps}
          />
        )}
      </DashboardPageIdContext.Provider>
    );
  };
  render(<DrillByModalWrapper />, {
    useDnd: true,
    useRedux: true,
    useRouter: true,
    initialState: {
      ...drillByModalState,
      ...overrideState,
    },
  });

  await userEvent.click(screen.getByRole('button', { name: 'Show modal' }));
  const dialog = await screen.findByRole('dialog');
  if (!overrideState.dashboardLayout) {
    expect(dialog).toHaveAccessibleName(`Drill by: ${chartName}`);
  }
};

beforeEach(() => {
  jest.spyOn(chartActions, 'requestChartDataResolved');
  fetchMock
    .post(CHART_DATA_ENDPOINT, { body: {} }, { name: CHART_DATA_ENDPOINT })
    .post(
      FORM_DATA_KEY_ENDPOINT,
      { key: '123' },
      { name: FORM_DATA_KEY_ENDPOINT },
    );
});

afterEach(async () => {
  // Await query building as well as fetches before clearing the request history.
  await act(async () => {
    await Promise.allSettled(
      jest
        .spyOn(chartActions, 'requestChartDataResolved')
        .mock.results.map(result => result.value),
    );
    await fetchMock.callHistory.flush(true);
  });
  fetchMock.removeRoutes().clearHistory();
  jest.restoreAllMocks();
});

test('should render the title', async () => {
  await renderModal();
  expect(screen.getByText(`Drill by: ${chartName}`)).toBeInTheDocument();
});

test('should render the button', async () => {
  await renderModal();
  expect(
    screen.getByRole('button', { name: 'Edit chart' }),
  ).toBeInTheDocument();
  expect(screen.getAllByRole('button', { name: 'Close' })).toHaveLength(2);
});

test('should close the modal', async () => {
  await renderModal();
  expect(screen.getByRole('dialog')).toBeInTheDocument();
  await userEvent.click(screen.getAllByRole('button', { name: 'Close' })[1]);
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
});

test('should render loading indicator', async () => {
  fetchMock.removeRoute(CHART_DATA_ENDPOINT);
  fetchMock.post(
    CHART_DATA_ENDPOINT,
    { body: {} },
    { name: CHART_DATA_ENDPOINT, delay: 1000 },
  );
  await renderModal();
  expect(screen.getByLabelText('Loading')).toBeInTheDocument();
});

test('should render alert banner when results fail to load', async () => {
  await renderModal();
  expect(
    await screen.findByText('There was an error loading the chart data'),
  ).toBeInTheDocument();
});

test('should generate Explore url', async () => {
  await renderModal({
    column: { column_name: 'name', verbose_name: null },
    drillByConfig: {
      filters: [{ col: 'gender', op: '==', val: 'boy' }],
      groupbyFieldName: 'groupby',
    },
  });
  await waitFor(() => fetchMock.callHistory.called(CHART_DATA_ENDPOINT));
  const expectedRequestPayload = {
    form_data: {
      ...omitBy(
        omit(formData, ['slice_id', 'slice_name', 'dashboards']),
        i => i === undefined,
      ),
      groupby: ['name'],
      adhoc_filters: [
        ...formData.adhoc_filters,
        {
          clause: 'WHERE',
          comparator: 'boy',
          expressionType: 'SIMPLE',
          operator: '==',
          operatorId: 'EQUALS',
          subject: 'gender',
        },
      ],
      slice_id: 0,
      result_format: 'json',
      result_type: 'full',
      force: false,
    },
    datasource_id: Number(formData.datasource.split('__')[0]),
    datasource_type: formData.datasource.split('__')[1],
  };

  const parsedRequestPayload = JSON.parse(
    fetchMock.callHistory.lastCall()?.options?.body as string,
  );

  expect(parsedRequestPayload.form_data).toEqual(
    expectedRequestPayload.form_data,
  );

  expect(
    await screen.findByRole('link', { name: 'Edit chart' }),
  ).toHaveAttribute('href', '/explore/?form_data_key=123&dashboard_page_id=1');
});

const OCT_2003 = Date.UTC(2003, 9, 1);
// The filter the Timeseries plugin sends for a click on the Oct 2003 bar.
const oct2003BucketFilter = {
  col: 'ds',
  op: '==' as const,
  val: OCT_2003,
  grain: 'P1M' as const,
  formattedVal: 'Oct 2003',
};
const oct2003AdhocFilter = {
  expressionType: 'SIMPLE',
  clause: 'WHERE',
  operator: '==',
  operatorId: 'EQUALS',
  subject: 'ds',
  comparator: OCT_2003,
  timeGrain: 'P1M',
};

const getLastChartDataFormData = () =>
  JSON.parse(
    fetchMock.callHistory.lastCall(CHART_DATA_ENDPOINT)?.options
      ?.body as string,
  ).form_data;

const getLastChartDataQuery = (): QueryObject =>
  JSON.parse(
    fetchMock.callHistory.lastCall(CHART_DATA_ENDPOINT)?.options
      ?.body as string,
  ).queries[0];

const temporalAdhocFilter = (subject: string, comparator: string) => ({
  clause: 'WHERE' as const,
  expressionType: 'SIMPLE' as const,
  operator: 'TEMPORAL_RANGE' as const,
  subject,
  comparator,
});

const RANGE = '2003-10-15 : 2005-01-01';
const shipFilter = temporalAdhocFilter('ship_date', '2003-01-01 : 2004-06-01');
const xAxisNoFilter = {
  col: 'ds',
  op: 'TEMPORAL_RANGE' as const,
  val: 'No filter',
};

// Time setups whose rules the backend applies to the chart and the drill.
const timeSetups: [string, Partial<QueryFormData>][] = [
  ['no time range', {}],
  ['a saved time range', { time_range: RANGE }],
  [
    'a dashboard time range',
    { time_range: 'No filter', extra_form_data: { time_range: RANGE } },
  ],
  [
    'a legacy dashboard time range',
    {
      time_range: 'No filter',
      extra_filters: [{ col: '__time_range', op: '==', val: RANGE }],
    },
  ],
  [
    'a time column and a dashboard x-axis filter',
    {
      time_range: RANGE,
      granularity_sqla: 'ds',
      extra_form_data: { filters: [xAxisNoFilter] },
    },
  ],
  [
    'a time column and a legacy x-axis filter',
    {
      time_range: RANGE,
      granularity_sqla: 'ds',
      extra_filters: [xAxisNoFilter],
    },
  ],
  [
    'a dashboard time column',
    { extra_form_data: { time_range: RANGE, granularity_sqla: 'ship_date' } },
  ],
  [
    'a custom SQL x-axis',
    {
      x_axis: { expressionType: 'SQL', sqlExpression: 'ds', label: 'ds' },
      time_range: RANGE,
    },
  ],
];

test.each(timeSetups)(
  'Drill by from a temporal bucket keeps the time filters of %s and adds the bucket',
  async (_, setup) => {
    const chartFormData = {
      ...omit(formData, 'time_range', 'granularity'),
      x_axis: 'ds',
      adhoc_filters: [shipFilter],
      ...setup,
    } as QueryFormData;
    await renderModal({
      column: { column_name: 'name', verbose_name: null },
      formData: chartFormData,
      drillByConfig: {
        filters: [oct2003BucketFilter],
        groupbyFieldName: 'groupby',
      },
    });
    await waitFor(() =>
      expect(fetchMock.callHistory.called(CHART_DATA_ENDPOINT)).toBe(true),
    );

    const drilledFormData = getLastChartDataFormData();
    // Every time setting of the chart is passed through untouched, so the
    // backend applies the same time rules to the drill as to the chart.
    [
      'x_axis',
      'time_range',
      'granularity_sqla',
      'extra_form_data',
      'extra_filters',
    ].forEach(key => expect(drilledFormData[key]).toEqual(chartFormData[key]));
    expect(drilledFormData.adhoc_filters).toEqual([
      shipFilter,
      oct2003AdhocFilter,
    ]);
    const chartQuery = buildQueryObject(chartFormData);
    const query = getLastChartDataQuery();
    expect(query.time_range).toEqual(chartQuery.time_range);
    expect(query.granularity).toEqual(chartQuery.granularity);
    // The bucket is a grained equality, which no query time range replaces.
    expect(query.filters).toEqual([
      ...(chartQuery.filters ?? []),
      { col: 'ds', op: '==', val: OCT_2003, grain: 'P1M' },
    ]);
  },
);

test('temporal drill sends the same bucket filter to the query, CSV and Explore', async () => {
  exportChartMock.mockClear();
  fetchMock.removeRoute(CHART_DATA_ENDPOINT);
  fetchMock.post(CHART_DATA_ENDPOINT, {
    result: [
      {
        data: [{ name: 'bucket', count: 67 }],
        colnames: ['name', 'count'],
        coltypes: [1, 0],
      },
    ],
  });
  await renderModal({
    column: { column_name: 'name', verbose_name: null },
    formData: {
      ...formData,
      x_axis: 'ds',
      time_range: RANGE,
      adhoc_filters: [shipFilter],
    },
    drillByConfig: {
      filters: [oct2003BucketFilter],
      groupbyFieldName: 'groupby',
    },
  });
  await waitFor(() =>
    expect(fetchMock.callHistory.called(CHART_DATA_ENDPOINT)).toBe(true),
  );
  const drilledFormData = getLastChartDataFormData();
  const tableRadio = await screen.findByRole('radio', { name: /table/i });
  await userEvent.click(tableRadio.closest('label') ?? tableRadio);
  await userEvent.click(
    await screen.findByRole('button', { name: 'Download' }),
  );
  await userEvent.hover(await screen.findByText('Export to CSV'));
  await userEvent.click(await screen.findByText('Without filter metadata'));
  const [exported] = exportChartMock.mock.lastCall;
  expect(exported.resultFormat).toBe('csv');
  expect(exported.formData.adhoc_filters).toEqual(
    drilledFormData.adhoc_filters,
  );
  expect(buildQueryObject(exported.formData).filters).toEqual(
    getLastChartDataQuery().filters,
  );
  const explorePayload = JSON.parse(
    JSON.parse(
      fetchMock.callHistory.lastCall(FORM_DATA_KEY_ENDPOINT)?.options
        ?.body as string,
    ).form_data,
  );
  expect(explorePayload.adhoc_filters).toEqual([
    shipFilter,
    oct2003AdhocFilter,
  ]);
  expect(explorePayload.time_range).toBe(RANGE);
});

test('nested temporal drills keep the outer bucket beside the new filters', async () => {
  const selection = jest.spyOn(contextMenu, 'useContextMenu');
  await renderModal({
    column: { column_name: 'name', verbose_name: null },
    formData: { ...formData, x_axis: 'ds', time_range: RANGE },
    drillByConfig: {
      filters: [oct2003BucketFilter],
      groupbyFieldName: 'groupby',
    },
  });
  await waitFor(() =>
    expect(fetchMock.callHistory.called(CHART_DATA_ENDPOINT)).toBe(true),
  );
  const shipBucket = {
    col: 'ship_date',
    op: '==' as const,
    val: Date.UTC(2004, 0, 1),
    grain: 'P1M' as const,
    formattedVal: 'Jan 2004',
  };
  act(() =>
    selection.mock.lastCall?.[2]?.(
      { column_name: 'gender', verbose_name: null },
      {
        filters: [shipBucket, { col: 'name', op: '==', val: 'Joe' }],
        groupbyFieldName: 'groupby',
      },
    ),
  );
  await waitFor(() =>
    expect(getLastChartDataFormData().groupby).toEqual(['gender']),
  );
  expect(getLastChartDataQuery().time_range).toBe(RANGE);
  expect(getLastChartDataQuery().filters).toEqual([
    { col: 'ds', op: '==', val: OCT_2003, grain: 'P1M' },
    { col: 'ship_date', op: '==', val: Date.UTC(2004, 0, 1), grain: 'P1M' },
    { col: 'name', op: '==', val: 'Joe' },
  ]);
});

test('Mixed Timeseries query B drills add the bucket to its own filters', async () => {
  const request = jest
    .spyOn(chartActions, 'requestChartDataResolved')
    .mockResolvedValue([]);
  const savedB = temporalAdhocFilter('ds', RANGE);
  await renderModal({
    column: { column_name: 'name', verbose_name: null },
    formData: {
      ...omit(formData, 'time_range'),
      adhoc_filters: [],
      groupby_b: ['ds'],
      adhoc_filters_b: [savedB],
    },
    drillByConfig: {
      filters: [oct2003BucketFilter],
      groupbyFieldName: 'groupby_b',
      adhocFilterFieldName: 'adhoc_filters_b',
    },
  });
  await waitFor(() => expect(request).toHaveBeenCalled());
  const drilled = request.mock.lastCall?.[0].formData;
  expect(drilled?.adhoc_filters_b).toEqual([savedB, oct2003AdhocFilter]);
  expect(drilled?.adhoc_filters).toEqual([]);
  expect(drilled?.time_range).toBeUndefined();
});

test('Drill by from a grained temporal bucket shows one bucket label in the breadcrumb', async () => {
  await renderModal({
    column: { column_name: 'name', verbose_name: null },
    drillByConfig: {
      filters: [oct2003BucketFilter],
      groupbyFieldName: 'groupby',
    },
  });

  const breadcrumbItems = screen.getAllByTestId('drill-by-breadcrumb-item');
  await waitFor(() =>
    expect(within(breadcrumbItems[0]).getByText(/\(Oct 2003\)$/)).toBeVisible(),
  );
  expect(screen.getAllByText(/\(Oct 2003\)$/)).toHaveLength(1);
  expect(breadcrumbItems[0]).not.toHaveTextContent(String(OCT_2003));
});

test('categorical Drill by keeps the chart and dashboard time range', async () => {
  await renderModal({
    column: { column_name: 'name', verbose_name: null },
    formData: {
      ...formData,
      time_range: 'Last year',
      extra_form_data: { time_range: '2003-01-01 : 2005-01-01' },
    },
    drillByConfig: {
      filters: [{ col: 'gender', op: '==', val: 'boy' }],
      groupbyFieldName: 'groupby',
    },
  });
  await waitFor(() =>
    expect(fetchMock.callHistory.called(CHART_DATA_ENDPOINT)).toBe(true),
  );

  const drilledFormData = getLastChartDataFormData();
  expect(drilledFormData.time_range).toEqual('Last year');
  expect(drilledFormData.extra_form_data.time_range).toEqual(
    '2003-01-01 : 2005-01-01',
  );
});

/** A response for a superseded drill must not replace the current one. */
async function assertLateRequestIgnored(
  requestKind: 'initial' | 'reload',
  outcome: 'success' | 'error',
): Promise<void> {
  let resolveOldRequest!: (value: QueryData[]) => void;
  let rejectOldRequest!: (reason: Error) => void;
  const oldRequest = new Promise<QueryData[]>((resolve, reject) => {
    resolveOldRequest = resolve;
    rejectOldRequest = reject;
  });
  let resolveNewRequest!: (value: QueryData[]) => void;
  const newRequest = new Promise<QueryData[]>(resolve => {
    resolveNewRequest = resolve;
  });
  const request = jest.spyOn(chartActions, 'requestChartDataResolved');
  if (requestKind === 'reload') {
    request.mockResolvedValueOnce([]);
  }
  request.mockReturnValueOnce(oldRequest).mockReturnValueOnce(newRequest);
  const selection = jest.spyOn(contextMenu, 'useContextMenu');
  const results = jest.spyOn(resultsTableView, 'useResultsTableView');

  await renderModal({
    column: { column_name: 'name', verbose_name: null },
    formData: { ...formData, time_range: 'Last year' },
  });
  if (requestKind === 'reload') {
    await waitFor(() =>
      expect(screen.queryByLabelText('Loading')).not.toBeInTheDocument(),
    );
    act(() => results.mock.lastCall?.[5]?.());
  }
  await waitFor(() =>
    expect(request).toHaveBeenCalledTimes(requestKind === 'reload' ? 2 : 1),
  );
  const oldSignal = request.mock.lastCall?.[1];
  act(() =>
    selection.mock.lastCall?.[2]?.(
      { column_name: 'gender', verbose_name: null },
      { filters: [oct2003BucketFilter], groupbyFieldName: 'groupby' },
    ),
  );
  await waitFor(() =>
    expect(request).toHaveBeenCalledTimes(requestKind === 'reload' ? 3 : 2),
  );
  expect(oldSignal?.aborted).toBe(true);

  await act(async () => {
    if (outcome === 'success') {
      resolveOldRequest([]);
    } else {
      rejectOldRequest(new Error('superseded request failed'));
    }
  });
  expect(screen.getByLabelText('Loading')).toBeInTheDocument();
  expect(results.mock.lastCall?.[0]).toBeUndefined();
  expect(screen.queryByTestId('drill-by-chart')).not.toBeInTheDocument();

  expect(request.mock.lastCall?.[0].formData.adhoc_filters).toContainEqual(
    oct2003AdhocFilter,
  );
  await act(async () => resolveNewRequest([]));
  expect(screen.queryByLabelText('Loading')).not.toBeInTheDocument();
  expect(screen.getByTestId('drill-by-chart')).toBeInTheDocument();
}

test('ignores a stale initial success after a further drill', async () => {
  await expect(
    assertLateRequestIgnored('initial', 'success'),
  ).resolves.toBeUndefined();
});

test('ignores a stale initial error after a further drill', async () => {
  await expect(
    assertLateRequestIgnored('initial', 'error'),
  ).resolves.toBeUndefined();
});

test('ignores a stale reload success after a further drill', async () => {
  await expect(
    assertLateRequestIgnored('reload', 'success'),
  ).resolves.toBeUndefined();
});

test('ignores a stale reload error after a further drill', async () => {
  await expect(
    assertLateRequestIgnored('reload', 'error'),
  ).resolves.toBeUndefined();
});

test('should render radio buttons', async () => {
  await renderModal();
  const chartRadio = screen.getByRole('radio', { name: /chart/i });
  const tableRadio = screen.getByRole('radio', { name: /table/i });

  expect(chartRadio).toBeInTheDocument();
  expect(tableRadio).toBeInTheDocument();
  expect(chartRadio).toBeChecked();
  expect(tableRadio).not.toBeChecked();
  await userEvent.click(tableRadio.closest('label') ?? tableRadio);
  expect(chartRadio).not.toBeChecked();
  expect(tableRadio).toBeChecked();
});

test('render breadcrumbs', async () => {
  await renderModal({
    column: { column_name: 'name', verbose_name: null },
    drillByConfig: {
      filters: [{ col: 'gender', op: '==', val: 'boy' }],
      groupbyFieldName: 'groupby',
    },
  });

  const breadcrumbItems = screen.getAllByTestId('drill-by-breadcrumb-item');
  expect(breadcrumbItems).toHaveLength(2);
  expect(
    within(breadcrumbItems[0]).getByText('gender (boy)'),
  ).toBeInTheDocument();
  expect(within(breadcrumbItems[1]).getByText('name')).toBeInTheDocument();

  await userEvent.click(screen.getByText('gender (boy)'));

  const newBreadcrumbItems = screen.getAllByTestId('drill-by-breadcrumb-item');
  // we need to assert that there is only 1 element now
  // eslint-disable-next-line jest-dom/prefer-in-document
  expect(newBreadcrumbItems).toHaveLength(1);
  expect(within(newBreadcrumbItems[0]).getByText('gender')).toBeInTheDocument();
});

test('breadcrumb items keep the same DOM node across re-renders', async () => {
  await renderModal({
    column: { column_name: 'name', verbose_name: null },
    drillByConfig: {
      filters: [{ col: 'gender', op: '==', val: 'boy' }],
      groupbyFieldName: 'groupby',
    },
  });

  const breadcrumbItems = screen.getAllByTestId('drill-by-breadcrumb-item');
  expect(breadcrumbItems).toHaveLength(2);
  const [firstBreadcrumb] = breadcrumbItems;

  // Switch the display mode to force a re-render of the modal.
  const tableRadio = screen.getByRole('radio', { name: /table/i });
  await userEvent.click(tableRadio.closest('label') ?? tableRadio);

  const newBreadcrumbItems = screen.getAllByTestId('drill-by-breadcrumb-item');
  expect(newBreadcrumbItems).toHaveLength(2);
  expect(newBreadcrumbItems[0]).toBe(firstBreadcrumb);
});

test('should render "Edit chart" as disabled without can_explore permission', async () => {
  await renderModal(
    {},
    {
      user: {
        ...drillByModalState.user,
        roles: { Admin: [['invalid_permission', 'Superset']] },
      },
    },
  );
  expect(screen.getByRole('button', { name: 'Edit chart' })).toBeDisabled();
});

test('should render "Edit chart" enabled with can_explore permission', async () => {
  await renderModal(
    {},
    {
      user: {
        ...drillByModalState.user,
        roles: { Admin: [['can_explore', 'Superset']] },
      },
    },
  );
  expect(screen.getByRole('button', { name: 'Edit chart' })).toBeEnabled();
});

// eslint-disable-next-line global-require, @typescript-eslint/no-var-requires
const { isEmbedded } = require('src/dashboard/util/isEmbedded');

beforeEach(() => {
  (isEmbedded as jest.Mock).mockClear();
});

afterEach(() => {
  (isEmbedded as jest.Mock).mockReturnValue(false);
});

test('should not render "Edit chart" button in embedded mode', async () => {
  (isEmbedded as jest.Mock).mockReturnValue(true);

  await renderModal();

  expect(
    screen.queryByRole('button', { name: 'Edit chart' }),
  ).not.toBeInTheDocument();
  const footerCloseButton = screen.getByTestId('close-drill-by-modal');
  expect(footerCloseButton).toHaveTextContent('Close');
});

test('should not call postFormData API in embedded mode', async () => {
  (isEmbedded as jest.Mock).mockReturnValue(true);

  await renderModal({
    column: { column_name: 'name', verbose_name: null },
    drillByConfig: {
      filters: [{ col: 'gender', op: '==', val: 'boy' }],
      groupbyFieldName: 'groupby',
    },
  });

  await waitFor(() => fetchMock.callHistory.called(CHART_DATA_ENDPOINT));

  expect(fetchMock.callHistory.called(FORM_DATA_KEY_ENDPOINT)).toBe(false);
});

test('should render "Edit chart" button in non-embedded mode', async () => {
  (isEmbedded as jest.Mock).mockReturnValue(false);

  await renderModal();

  expect(
    screen.getByRole('button', { name: 'Edit chart' }),
  ).toBeInTheDocument();
});

test('should call postFormData API in non-embedded mode', async () => {
  (isEmbedded as jest.Mock).mockReturnValue(false);

  await renderModal({
    column: { column_name: 'name', verbose_name: null },
    drillByConfig: {
      filters: [{ col: 'gender', op: '==', val: 'boy' }],
      groupbyFieldName: 'groupby',
    },
  });

  await waitFor(() => fetchMock.callHistory.called(CHART_DATA_ENDPOINT));

  await waitFor(() => {
    expect(fetchMock.callHistory.called(FORM_DATA_KEY_ENDPOINT)).toBe(true);
  });

  expect(
    await screen.findByRole('link', { name: 'Edit chart' }),
  ).toHaveAttribute('href', '/explore/?form_data_key=123&dashboard_page_id=1');
});

const customSqlDimension = {
  expressionType: 'SQL' as const,
  label: 'region_upper',
  sqlExpression: 'UPPER(region)',
};
const customSqlDimensionDrill: Partial<DrillByModalProps> = {
  column: { column_name: 'name', verbose_name: null },
  drillByConfig: {
    filters: [{ col: customSqlDimension, op: '==', val: 'US' }],
    groupbyFieldName: 'groupby',
  },
};

test('embedded Drill by on a custom SQL dimension filters on the dimension itself', async () => {
  (isEmbedded as jest.Mock).mockReturnValue(true);

  await renderModal(customSqlDimensionDrill);
  await waitFor(() =>
    expect(fetchMock.callHistory.called(CHART_DATA_ENDPOINT)).toBe(true),
  );

  const chartQuery = buildQueryObject(formData);
  const query = getLastChartDataQuery();
  expect(query.filters).toEqual([
    ...(chartQuery.filters ?? []),
    { col: customSqlDimension, op: '==', val: 'US' },
  ]);
  // The click adds no SQL of its own to the request.
  expect(query.extras?.where).toEqual(chartQuery.extras?.where);
  expect(query.extras?.having).toEqual(chartQuery.extras?.having);
});

test('Drill by on a custom SQL dimension outside embedded mode sends the compiled comparison', async () => {
  (isEmbedded as jest.Mock).mockReturnValue(false);

  await renderModal(customSqlDimensionDrill);
  await waitFor(() =>
    expect(fetchMock.callHistory.called(CHART_DATA_ENDPOINT)).toBe(true),
  );

  const chartQuery = buildQueryObject(formData);
  const query = getLastChartDataQuery();
  expect(query.filters).toEqual(chartQuery.filters ?? []);
  expect(query.extras?.where).toBe("((UPPER(region)) = 'US')");
});

test('embedded Drill by on a dataset column sends the same filter as outside embedded mode', async () => {
  const drill: Partial<DrillByModalProps> = {
    column: { column_name: 'name', verbose_name: null },
    drillByConfig: {
      filters: [{ col: 'gender', op: '==', val: 'boy' }],
      groupbyFieldName: 'groupby',
    },
  };
  (isEmbedded as jest.Mock).mockReturnValue(true);
  await renderModal(drill);
  await waitFor(() =>
    expect(fetchMock.callHistory.called(CHART_DATA_ENDPOINT)).toBe(true),
  );

  const chartQuery = buildQueryObject(formData);
  const query = getLastChartDataQuery();
  expect(query.filters).toEqual([
    ...(chartQuery.filters ?? []),
    { col: 'gender', op: '==', val: 'boy' },
  ]);
  expect(query.extras?.where).toEqual(chartQuery.extras?.where);
});

// Kept local to the table tests. A file-level beforeEach would replace the
// empty chart-data response for every test, including the error-banner case.
const mockLargeChartDataset = () => {
  const mockLargeDataset = {
    result: [
      {
        data: Array.from({ length: 100 }, (_, i) => ({
          state: `State${i}`,
          sum__num: 1000 + i,
        })),
        colnames: ['state', 'sum__num'],
        coltypes: [1, 0],
      },
    ],
  };

  fetchMock.removeRoute(CHART_DATA_ENDPOINT);
  fetchMock.post(CHART_DATA_ENDPOINT, mockLargeDataset, {
    name: CHART_DATA_ENDPOINT,
  });
};

test('should render table view when Table radio is selected', async () => {
  mockLargeChartDataset();
  await renderModal({
    column: { column_name: 'state', verbose_name: null },
    drillByConfig: {
      filters: [{ col: 'gender', op: '==', val: 'boy' }],
      groupbyFieldName: 'groupby',
    },
  });

  // Switch to table view
  const tableRadio = await screen.findByRole('radio', { name: /table/i });
  await userEvent.click(tableRadio.closest('label') ?? tableRadio);

  // Wait for table to render
  await waitFor(() => {
    expect(screen.getByTestId('drill-by-results-table')).toBeInTheDocument();
  });
});

test('should render data in table view', async () => {
  mockLargeChartDataset();
  await renderModal({
    column: { column_name: 'state', verbose_name: null },
    drillByConfig: {
      filters: [{ col: 'gender', op: '==', val: 'boy' }],
      groupbyFieldName: 'groupby',
    },
  });

  // Switch to table view
  const tableRadio = await screen.findByRole('radio', { name: /table/i });
  await userEvent.click(tableRadio.closest('label') ?? tableRadio);

  await waitFor(() => {
    expect(screen.getByTestId('drill-by-results-table')).toBeInTheDocument();
  });

  // Check that data is rendered in the grid
  await waitFor(() => {
    expect(screen.getByText('State0')).toBeInTheDocument();
  });
});

test('table view shows the dataset labels for columns and metrics', async () => {
  mockLargeChartDataset();
  await renderModal({
    column: { column_name: 'state', verbose_name: 'State Name' },
    dataset: {
      ...dataset,
      verbose_map: { state: 'State Name', sum__num: 'Total Births' },
    },
    drillByConfig: {
      filters: [{ col: 'gender', op: '==', val: 'boy' }],
      groupbyFieldName: 'groupby',
    },
  });

  const tableRadio = await screen.findByRole('radio', { name: /table/i });
  await userEvent.click(tableRadio.closest('label') ?? tableRadio);

  const table = await screen.findByTestId('drill-by-results-table');
  expect(await within(table).findByText('Total Births')).toBeInTheDocument();
  expect(within(table).getByText('State Name')).toBeInTheDocument();
  expect(within(table).queryByText('sum__num')).not.toBeInTheDocument();
});

test('table view labels the leading metric of pivoted multi-metric columns', async () => {
  fetchMock.removeRoute(CHART_DATA_ENDPOINT);
  fetchMock.post(
    CHART_DATA_ENDPOINT,
    {
      result: [
        {
          data: [{ ds: 1230768000000, 'sum__num, boy': 100, 'count, boy': 3 }],
          colnames: ['ds', 'sum__num, boy', 'count, boy'],
          coltypes: [2, 0, 0],
          label_map: {
            ds: ['ds'],
            'sum__num, boy': ['sum__num', 'boy'],
            'count, boy': ['count', 'boy'],
          },
        },
      ],
    },
    { name: CHART_DATA_ENDPOINT },
  );
  await renderModal({
    column: { column_name: 'gender', verbose_name: null },
    dataset: {
      ...dataset,
      verbose_map: { sum__num: 'Total Births', count: 'Row Count' },
    },
    drillByConfig: {
      filters: [{ col: 'state', op: '==', val: 'CA' }],
      groupbyFieldName: 'groupby',
    },
  });

  const tableRadio = await screen.findByRole('radio', { name: /table/i });
  await userEvent.click(tableRadio.closest('label') ?? tableRadio);

  const table = await screen.findByTestId('drill-by-results-table');
  expect(
    await within(table).findByText('Total Births, boy'),
  ).toBeInTheDocument();
  expect(within(table).getByText('Row Count, boy')).toBeInTheDocument();
  expect(within(table).queryByText('sum__num, boy')).not.toBeInTheDocument();
  expect(within(table).queryByText('count, boy')).not.toBeInTheDocument();
});

test('table view copies the dataset labels as headers', async () => {
  mockLargeChartDataset();
  // @ts-expect-error
  global.featureFlags = { [FeatureFlag.GranularExportControls]: true };
  const copyToClipboardSpy = jest.spyOn(copyUtils, 'default');
  await renderModal(
    {
      column: { column_name: 'state', verbose_name: 'State Name' },
      dataset: {
        ...dataset,
        verbose_map: { state: 'State Name', sum__num: 'Total Births' },
      },
      drillByConfig: {
        filters: [{ col: 'gender', op: '==', val: 'boy' }],
        groupbyFieldName: 'groupby',
      },
    },
    {
      user: {
        ...mockState.user,
        roles: { gamma: [['can_copy_clipboard', 'Superset']] },
      },
    },
  );

  const tableRadio = await screen.findByRole('radio', { name: /table/i });
  await userEvent.click(tableRadio.closest('label') ?? tableRadio);
  const table = await screen.findByTestId('drill-by-results-table');
  await within(table).findByText('Total Births');

  await userEvent.click(within(table).getByLabelText('Copy'));
  expect(copyToClipboardSpy).toHaveBeenCalledTimes(1);
  const value = await copyToClipboardSpy.mock.calls[0][0]();
  expect(value.split('\n')[0]).toBe('State Name\tTotal Births');
  expect(value.split('\n')[1]).toBe('State0\t1000');

  copyToClipboardSpy.mockRestore();
  // @ts-expect-error
  global.featureFlags = {};
});

test('should maintain table state when switching between Chart and Table views', async () => {
  mockLargeChartDataset();
  await renderModal({
    column: { column_name: 'state', verbose_name: null },
    drillByConfig: {
      filters: [{ col: 'gender', op: '==', val: 'boy' }],
      groupbyFieldName: 'groupby',
    },
  });

  const chartRadio = screen.getByRole('radio', { name: /chart/i });
  const tableRadio = screen.getByRole('radio', { name: /table/i });

  // Switch to table view
  await userEvent.click(tableRadio.closest('label') ?? tableRadio);
  await waitFor(() => {
    expect(screen.getByTestId('drill-by-results-table')).toBeInTheDocument();
  });

  // Switch back to chart view
  await userEvent.click(chartRadio.closest('label') ?? chartRadio);
  await waitFor(() => {
    expect(screen.getByTestId('drill-by-chart')).toBeInTheDocument();
  });

  // Switch back to table view - should maintain state
  await userEvent.click(tableRadio.closest('label') ?? tableRadio);
  await waitFor(() => {
    expect(screen.getByTestId('drill-by-results-table')).toBeInTheDocument();
  });
});

test('should not cause infinite re-renders with pagination', async () => {
  mockLargeChartDataset();
  // Mock console.error to catch potential infinite loop warnings
  const originalError = console.error;
  const consoleErrorSpy = jest.fn();
  console.error = consoleErrorSpy;

  await renderModal({
    column: { column_name: 'state', verbose_name: null },
    drillByConfig: {
      filters: [{ col: 'gender', op: '==', val: 'boy' }],
      groupbyFieldName: 'groupby',
    },
  });

  // Switch to table view
  const tableRadio = await screen.findByRole('radio', { name: /table/i });
  await userEvent.click(tableRadio.closest('label') ?? tableRadio);

  await waitFor(() => {
    expect(screen.getByTestId('drill-by-results-table')).toBeInTheDocument();
  });

  // Check that no infinite loop errors were logged
  expect(consoleErrorSpy).not.toHaveBeenCalledWith(
    expect.stringContaining('Maximum update depth exceeded'),
  );

  console.error = originalError;
});

test('should handle empty results in table view', async () => {
  // Mock empty dataset response
  fetchMock.removeRoute(CHART_DATA_ENDPOINT);
  fetchMock.post(
    CHART_DATA_ENDPOINT,
    {
      result: [
        {
          data: [],
          colnames: ['state', 'sum__num'],
          coltypes: [1, 0],
        },
      ],
    },
    { name: CHART_DATA_ENDPOINT },
  );

  await renderModal({
    column: { column_name: 'state', verbose_name: null },
    drillByConfig: {
      filters: [{ col: 'gender', op: '==', val: 'boy' }],
      groupbyFieldName: 'groupby',
    },
  });

  // Switch to table view
  const tableRadio = await screen.findByRole('radio', { name: /table/i });
  await userEvent.click(tableRadio.closest('label') ?? tableRadio);

  await waitFor(() => {
    expect(screen.getByTestId('drill-by-results-table')).toBeInTheDocument();
  });

  // ag-grid shows its own empty overlay when there are no rows
  const tableContainer = screen.getByTestId('drill-by-results-table');
  expect(tableContainer).toBeInTheDocument();
});

test('should render grid in table view', async () => {
  mockLargeChartDataset();
  await renderModal({
    column: { column_name: 'state', verbose_name: null },
    drillByConfig: {
      filters: [{ col: 'gender', op: '==', val: 'boy' }],
      groupbyFieldName: 'groupby',
    },
  });

  // Switch to table view
  const tableRadio = await screen.findByRole('radio', { name: /table/i });
  await userEvent.click(tableRadio.closest('label') ?? tableRadio);

  await waitFor(() => {
    expect(screen.getByTestId('drill-by-results-table')).toBeInTheDocument();
  });

  // Table should still be rendered without crashes
  expect(screen.getByTestId('drill-by-results-table')).toBeInTheDocument();
});

test('CSV download calls exportChart with drilledFormData', async () => {
  mockLargeChartDataset();
  exportChartMock.mockClear();
  await renderModal({
    column: { column_name: 'state', verbose_name: null },
    drillByConfig: {
      filters: [{ col: 'gender', op: '==', val: 'boy' }],
      groupbyFieldName: 'groupby',
    },
  });

  const tableRadio = await screen.findByRole('radio', { name: /table/i });
  await userEvent.click(tableRadio.closest('label') ?? tableRadio);
  await waitFor(() =>
    expect(screen.getByTestId('drill-by-results-table')).toBeInTheDocument(),
  );

  await userEvent.click(
    await screen.findByRole('button', { name: 'Download' }),
  );
  await userEvent.hover(await screen.findByText('Export to CSV'));
  await userEvent.click(await screen.findByText('Without filter metadata'));

  expect(exportChartMock).toHaveBeenCalledTimes(1);
  expect(exportChartMock).toHaveBeenCalledWith(
    expect.objectContaining({
      resultFormat: 'csv',
      resultType: 'full',
      formData: expect.objectContaining({
        slice_id: 0,
        slice_name: `Drill by: ${chartName}`,
      }),
    }),
  );
});

test('CSV download passes the selected filter metadata mode', async () => {
  mockLargeChartDataset();
  exportChartMock.mockClear();
  await renderModal({
    column: { column_name: 'state', verbose_name: null },
    drillByConfig: {
      filters: [{ col: 'gender', op: '==', val: 'boy' }],
      groupbyFieldName: 'groupby',
    },
  });

  const tableRadio = await screen.findByRole('radio', { name: /table/i });
  await userEvent.click(tableRadio.closest('label') ?? tableRadio);
  await waitFor(() =>
    expect(screen.getByTestId('drill-by-results-table')).toBeInTheDocument(),
  );

  await userEvent.click(
    await screen.findByRole('button', { name: 'Download' }),
  );
  await userEvent.hover(await screen.findByText('Export to CSV'));
  await userEvent.click(
    await screen.findByText('Include filters as a separate file'),
  );

  expect(exportChartMock).toHaveBeenCalledWith(
    expect.objectContaining({
      resultFormat: 'csv',
      resultType: 'full',
      filterMetadata: FilterMetadata.Separate,
    }),
  );
});

test('CSV download omits the chart name when no dashboard chart matches', async () => {
  mockLargeChartDataset();
  exportChartMock.mockClear();
  await renderModal(
    {
      column: { column_name: 'state', verbose_name: null },
    },
    {
      dashboardLayout: { past: [], present: {}, future: [] },
    },
  );

  const tableRadio = await screen.findByRole('radio', { name: /table/i });
  await userEvent.click(tableRadio.closest('label') ?? tableRadio);
  await waitFor(() =>
    expect(screen.getByTestId('drill-by-results-table')).toBeInTheDocument(),
  );

  await userEvent.click(
    await screen.findByRole('button', { name: 'Download' }),
  );
  await userEvent.hover(await screen.findByText('Export to CSV'));
  await userEvent.click(await screen.findByText('Without filter metadata'));

  expect(exportChartMock).toHaveBeenCalledWith(
    expect.objectContaining({
      formData: expect.not.objectContaining({
        slice_name: expect.anything(),
      }),
    }),
  );
});

test('XLSX download calls exportChart with xlsx format', async () => {
  mockLargeChartDataset();
  exportChartMock.mockClear();
  await renderModal({
    column: { column_name: 'state', verbose_name: null },
    drillByConfig: {
      filters: [{ col: 'gender', op: '==', val: 'boy' }],
      groupbyFieldName: 'groupby',
    },
  });

  const tableRadio = await screen.findByRole('radio', { name: /table/i });
  await userEvent.click(tableRadio.closest('label') ?? tableRadio);
  await waitFor(() =>
    expect(screen.getByTestId('drill-by-results-table')).toBeInTheDocument(),
  );

  await userEvent.click(
    await screen.findByRole('button', { name: 'Download' }),
  );
  await userEvent.click(await screen.findByText('Export to Excel'));

  expect(exportChartMock).toHaveBeenCalledTimes(1);
  expect(exportChartMock).toHaveBeenCalledWith(
    expect.objectContaining({
      resultFormat: 'xlsx',
      resultType: 'full',
      formData: expect.objectContaining({ slice_id: 0 }),
    }),
  );
});
