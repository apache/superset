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
import { useEffect, useState } from 'react';
import { cloneDeep, omit } from 'lodash-es';
import {
  act,
  screen,
  render,
  waitFor,
  userEvent,
} from 'spec/helpers/testing-library';
import {
  ChartMetadata,
  getChartMetadataRegistry,
  JsonObject,
  QueryMode,
  VizType,
} from '@superset-ui/core';
import { setupAGGridModules } from '@superset-ui/core/components/ThemedAgGridReact';
import {
  getChartDataRequest,
  getDatasourceSamples,
} from 'src/components/Chart/chartAction';
import { DataTablesPane } from '..';
import { ResultsPaneOnDashboard } from '../components';
import {
  getRequestOwnState,
  useResultsPane,
  withPaneSort,
} from '../components/useResultsPane';
import * as exploreUtils from 'src/explore/exploreUtils';
import { buildQuery as buildTableQuery } from '../../../../../plugins/plugin-chart-table/src/buildQuery';
import type { TableChartFormData } from '../../../../../plugins/plugin-chart-table/src/types';
import { buildQueryUncached as buildAgGridQuery } from '../../../../../plugins/plugin-chart-ag-grid-table/src/buildQuery';
import { DataTablesPaneProps } from '../types';
import {
  createDataTablesPaneProps,
  createResultsPaneOnDashboardProps,
} from './fixture';

// Mocked so each test can assert whether the results branch hit the network.
jest.mock('src/components/Chart/chartAction', () => ({
  getChartDataRequest: jest.fn(),
  getDatasourceSamples: jest.fn(),
}));

const mockedGetChartDataRequest = getChartDataRequest as jest.Mock;
const mockedGetDatasourceSamples = getDatasourceSamples as jest.Mock;

beforeAll(() => {
  setupAGGridModules();
});

test('reuses queriesResponse from Redux and skips the results API call (v1 charts)', async () => {
  mockedGetChartDataRequest.mockReset();
  const props = createResultsPaneOnDashboardProps({
    sliceId: 201,
    queriesResponse: [
      {
        colnames: ['genre'],
        collabels: ['Genre'],
        coltypes: [1],
        data: [{ genre: 'Action' }, { genre: 'Horror' }],
        rowcount: 2,
      },
    ],
  });

  render(<ResultsPaneOnDashboard {...props} />, { useRedux: true });

  expect(await screen.findByText('Genre')).toBeVisible();
  expect(screen.getByText('Action')).toBeVisible();
  expect(screen.getByText('Horror')).toBeVisible();
  expect(mockedGetChartDataRequest).not.toHaveBeenCalled();
});

test('falls back to the results API for legacy charts without a typed queriesResponse', async () => {
  mockedGetChartDataRequest.mockReset();
  mockedGetChartDataRequest.mockResolvedValue({
    json: {
      result: [
        {
          colnames: ['genre'],
          collabels: ['Genre'],
          coltypes: [1],
          data: [{ genre: 'Drama' }],
          rowcount: 1,
        },
      ],
    },
  });
  const props = createResultsPaneOnDashboardProps({ sliceId: 202 });

  render(<ResultsPaneOnDashboard {...props} />, { useRedux: true });

  expect(await screen.findByText('Genre')).toBeVisible();
  expect(screen.getByText('Drama')).toBeVisible();
  expect(mockedGetChartDataRequest).toHaveBeenCalledTimes(1);
});

test('falls back to the results API when queriesResponse has no colnames', async () => {
  mockedGetChartDataRequest.mockReset();
  mockedGetChartDataRequest.mockResolvedValue({
    json: {
      result: [
        {
          colnames: ['genre'],
          coltypes: [1],
          data: [{ genre: 'Thriller' }],
          rowcount: 1,
        },
      ],
    },
  });
  const props = createResultsPaneOnDashboardProps({
    sliceId: 203,
    queriesResponse: [{ data: [{ genre: 'ignored' }] }],
  });

  render(<ResultsPaneOnDashboard {...props} />, { useRedux: true });

  expect(await screen.findByText('Thriller')).toBeVisible();
  expect(mockedGetChartDataRequest).toHaveBeenCalledTimes(1);
});

test('falls back to the API when queriesResponse has colnames but not the full v1 shape', async () => {
  mockedGetChartDataRequest.mockReset();
  mockedGetChartDataRequest.mockResolvedValue({
    json: {
      result: [
        {
          colnames: ['genre'],
          coltypes: [1],
          data: [{ genre: 'Indie' }],
          rowcount: 1,
        },
      ],
    },
  });
  const props = createResultsPaneOnDashboardProps({
    sliceId: 207,
    // colnames present but coltypes/data missing: not a real v1 result
    queriesResponse: [{ colnames: ['genre'] }],
  });

  render(<ResultsPaneOnDashboard {...props} />, { useRedux: true });

  expect(await screen.findByText('Indie')).toBeVisible();
  expect(mockedGetChartDataRequest).toHaveBeenCalledTimes(1);
});

test("reuse path doesn't apply the chart's row limit again (no extra query)", async () => {
  mockedGetChartDataRequest.mockReset();
  // Resampling adds rows after the limit, and the second query of a mixed chart
  // has a limit of its own.
  const props = createResultsPaneOnDashboardProps({
    sliceId: 204,
    rowLimit: 2,
    queriesResponse: [
      {
        colnames: ['genre'],
        coltypes: [1],
        data: [
          { genre: 'Action' },
          { genre: 'Horror' },
          { genre: 'Comedy' },
          { genre: 'Drama' },
          { genre: 'Sci-Fi' },
        ],
        rowcount: 5,
      },
    ],
  });

  render(<ResultsPaneOnDashboard {...props} />, { useRedux: true });

  expect(await screen.findByText('Action')).toBeVisible();
  expect(screen.getByText('Sci-Fi')).toBeVisible();
  expect(screen.getByText('5 rows')).toBeVisible();
  expect(mockedGetChartDataRequest).not.toHaveBeenCalled();

  await userEvent.hover(screen.getByText('5 rows'));
  expect(await screen.findByRole('tooltip')).toHaveTextContent(
    'The row limit set for the chart was reached',
  );
});

test('re-queries the server instead of reusing chart data after a server-side sort', async () => {
  mockedGetChartDataRequest.mockReset();
  mockedGetChartDataRequest.mockResolvedValue({
    json: {
      result: [
        {
          colnames: ['genre'],
          coltypes: [1],
          data: [{ genre: 'Western' }, { genre: 'Thriller' }],
          rowcount: 2,
        },
      ],
    },
  });
  const props = createResultsPaneOnDashboardProps({
    sliceId: 209,
    rowLimit: 2,
    queriesResponse: [
      {
        colnames: ['genre'],
        coltypes: [1],
        data: [{ genre: 'Action' }, { genre: 'Horror' }, { genre: 'Comedy' }],
        rowcount: 3,
      },
    ],
  });

  const { container } = render(<ResultsPaneOnDashboard {...props} />, {
    useRedux: true,
  });

  expect(await screen.findByText('Action')).toBeVisible();
  expect(mockedGetChartDataRequest).not.toHaveBeenCalled();

  const header = await waitFor(() => {
    const label = container.querySelector('.ag-header-cell-label');
    expect(label).toBeInTheDocument();
    return label as HTMLElement;
  });
  await userEvent.click(header);

  await waitFor(() =>
    expect(mockedGetChartDataRequest).toHaveBeenCalledWith(
      expect.objectContaining({
        formData: expect.objectContaining({ orderby: [['genre', true]] }),
      }),
    ),
  );
  expect(await screen.findByText('Western')).toBeInTheDocument();
});

const sortResult = (genres: string[]) => ({
  json: {
    result: [
      {
        colnames: ['genre'],
        coltypes: [1],
        data: genres.map(genre => ({ genre })),
        rowcount: genres.length,
      },
    ],
  },
});

const threeGenres = [
  {
    colnames: ['genre'],
    coltypes: [1],
    data: [{ genre: 'Action' }, { genre: 'Horror' }, { genre: 'Comedy' }],
    rowcount: 3,
  },
];

const clickFirstHeader = async (container: HTMLElement) => {
  const header = await waitFor(() => {
    const label = container.querySelector('.ag-header-cell-label');
    expect(label).toBeInTheDocument();
    return label as HTMLElement;
  });
  await userEvent.click(header);
};

test('the clicked sort replaces the saved raw sort and the paginated sort in the request', async () => {
  mockedGetChartDataRequest.mockReset();
  mockedGetChartDataRequest.mockResolvedValue(sortResult(['Western']));
  const props = createResultsPaneOnDashboardProps({
    sliceId: 241,
    rowLimit: 2,
    queriesResponse: threeGenres,
  });
  const { container } = render(
    <ResultsPaneOnDashboard
      {...props}
      queryFormData={{
        ...props.queryFormData,
        order_by_cols: ['["city", false]'],
      }}
      ownState={{ sortBy: [{ key: 'city', desc: true }] }}
    />,
    { useRedux: true },
  );
  expect(await screen.findByText('Action')).toBeVisible();

  await clickFirstHeader(container);

  await waitFor(() => expect(mockedGetChartDataRequest).toHaveBeenCalled());
  const [[{ formData, ownState }]] = mockedGetChartDataRequest.mock.calls;
  expect(formData.orderby).toEqual([['genre', true]]);
  expect(formData).not.toHaveProperty('order_by_cols');
  expect(ownState).not.toHaveProperty('sortBy');
});

test('a sort is dropped once the chart query changes', async () => {
  mockedGetChartDataRequest.mockReset();
  mockedGetChartDataRequest.mockResolvedValue(sortResult(['Western']));
  const props = createResultsPaneOnDashboardProps({
    sliceId: 242,
    rowLimit: 2,
    queriesResponse: threeGenres,
  });
  const { container, rerender } = render(
    <ResultsPaneOnDashboard {...props} />,
    { useRedux: true },
  );
  expect(await screen.findByText('Action')).toBeVisible();
  await clickFirstHeader(container);
  await waitFor(() =>
    expect(mockedGetChartDataRequest).toHaveBeenCalledWith(
      expect.objectContaining({
        formData: expect.objectContaining({ orderby: [['genre', true]] }),
      }),
    ),
  );

  mockedGetChartDataRequest.mockResolvedValue(sortResult(['Drama']));
  rerender(
    <ResultsPaneOnDashboard
      {...props}
      queryFormData={{
        ...props.queryFormData,
        datasource: '99__table',
        viz_type: VizType.PivotTable,
      }}
      queriesResponse={null}
    />,
  );

  expect(await screen.findByText('Drama')).toBeInTheDocument();
  const [{ formData }] = mockedGetChartDataRequest.mock.calls.at(-1);
  expect(formData.datasource).toBe('99__table');
  expect(formData).not.toHaveProperty('orderby');
});

test('sorts a page of a server-paginated chart on the server, even below the row limit', async () => {
  mockedGetChartDataRequest.mockReset();
  mockedGetChartDataRequest
    .mockResolvedValueOnce(sortResult(['Action', 'Horror']))
    .mockResolvedValue(sortResult(['Western']));
  const props = createResultsPaneOnDashboardProps({
    sliceId: 243,
    queriesResponse: threeGenres,
  });
  const { container } = render(
    <ResultsPaneOnDashboard
      {...props}
      queryFormData={{ ...props.queryFormData, server_pagination: true }}
      ownState={{ currentPage: 0, pageSize: 2 }}
    />,
    { useRedux: true },
  );
  expect(await screen.findByText('Action')).toBeVisible();

  await clickFirstHeader(container);

  await waitFor(() =>
    expect(mockedGetChartDataRequest).toHaveBeenLastCalledWith(
      expect.objectContaining({
        formData: expect.objectContaining({ orderby: [['genre', true]] }),
      }),
    ),
  );
  expect(await screen.findByText('Western')).toBeInTheDocument();
});

test('sorts on the client when the chart plugin does not put the requested sort first', async () => {
  mockedGetChartDataRequest.mockReset();
  const buildPayload = jest
    .spyOn(exploreUtils, 'buildV1ChartDataPayload')
    .mockResolvedValue({
      queries: [{ orderby: [['city', false]] }],
    } as unknown as Awaited<
      ReturnType<typeof exploreUtils.buildV1ChartDataPayload>
    >);
  const props = createResultsPaneOnDashboardProps({
    sliceId: 244,
    rowLimit: 2,
    queriesResponse: threeGenres,
  });
  const { container } = render(<ResultsPaneOnDashboard {...props} />, {
    useRedux: true,
  });
  expect(await screen.findByText('Action')).toBeVisible();
  await waitFor(() => expect(buildPayload).toHaveBeenCalled());

  await clickFirstHeader(container);

  expect(mockedGetChartDataRequest).not.toHaveBeenCalled();
  buildPayload.mockRestore();
});

test.each([
  ['plugin-chart-table', buildTableQuery],
  ['plugin-chart-ag-grid-table', buildAgGridQuery],
])(
  '%s puts the pane sort ahead of the saved and paginated sorts',
  (_, buildQuery) => {
    const formData: TableChartFormData = {
      datasource: '1__table',
      viz_type: VizType.Table,
      query_mode: QueryMode.Raw,
      all_columns: ['city', 'state'],
      order_by_cols: ['["city", false]'],
      server_pagination: true,
      row_limit: 1000,
    };
    const ownState = {
      sortBy: [{ key: 'city', desc: true }],
      currentPage: 0,
      pageSize: 50,
    };
    const clicked: [string, boolean][] = [['state', true]];

    const [saved] = buildQuery(formData, { ownState }).queries;
    expect(saved.orderby?.[0]?.[0]).toBe('city');

    const [query] = buildQuery(withPaneSort(formData, clicked), {
      ownState: getRequestOwnState(ownState, clicked),
    }).queries;
    expect(query.orderby?.[0]).toEqual(['state', true]);
  },
);

test.each<[string, number, boolean, string, string, number]>([
  ['shows more of the data it reuses', 231, false, '1k rows', '1.5k rows', 0],
  ['does not request the same rows again', 232, true, '3 rows', '3 rows', 1],
])(
  "a row limit above the chart's own %s (chart %i, server pagination: %s)",
  async (_, sliceId, isServerPaginated, before, after, requestCount) => {
    const createResult = (length: number) => ({
      colnames: ['genre'],
      coltypes: [1],
      data: Array.from({ length }, (_, i) => ({ genre: `genre-${i}` })),
      rowcount: length,
    });
    mockedGetChartDataRequest.mockReset();
    mockedGetChartDataRequest.mockResolvedValue({
      json: { result: [createResult(3)] },
    });
    const props = createResultsPaneOnDashboardProps({
      sliceId,
      rowLimit: 100,
      queriesResponse: [createResult(1500)],
    });
    render(
      <ResultsPaneOnDashboard
        {...props}
        queryFormData={{
          ...props.queryFormData,
          server_pagination: isServerPaginated,
        }}
      />,
      { useRedux: true },
    );
    const rowCountLabel = await screen.findByTestId('row-count-label');
    expect(rowCountLabel).toHaveTextContent(before);

    await userEvent.click(screen.getByRole('combobox'));
    await userEvent.click(await screen.findByText('5k rows'));

    await waitFor(() =>
      expect(screen.getByTestId('row-count-label')).toHaveTextContent(after),
    );
    expect(mockedGetChartDataRequest).toHaveBeenCalledTimes(requestCount);
  },
);

test("warns about this pane's own row limit, not the chart's, when the pane's selector is what caps the result", async () => {
  mockedGetChartDataRequest.mockReset();
  // chart row_limit (2000) is well above this pane's default 1000-row
  // selector, so the selector - not the chart - is what truncates here.
  const props = createResultsPaneOnDashboardProps({
    sliceId: 208,
    rowLimit: 2000,
    queriesResponse: [
      {
        colnames: ['genre'],
        coltypes: [1],
        data: Array.from({ length: 1500 }, (_, i) => ({
          genre: `genre-${i}`,
        })),
        rowcount: 1500,
      },
    ],
  });

  render(<ResultsPaneOnDashboard {...props} />, { useRedux: true });

  const rowCountLabel = await screen.findByTestId('row-count-label');
  expect(rowCountLabel).toHaveTextContent('1k rows');

  await userEvent.hover(rowCountLabel);
  const tooltip = await screen.findByRole('tooltip');
  expect(tooltip).toHaveTextContent(
    'The row limit selected for this pane was reached',
  );
  expect(tooltip).not.toHaveTextContent('for the chart');
});

test.each<[string, number, JsonObject, number, number, string | null]>([
  // Second query of a mixed chart
  ['below its own limit', 1, { row_limit: 2, row_limit_b: 9 }, 5, 5, null],
  ['at its own limit', 1, { row_limit: 9, row_limit_b: 5 }, 5, 5, 'the chart'],
  ['at the only limit', 1, { row_limit: 5 }, 5, 5, 'the chart'],
  // First query
  ['at its limit', 0, { row_limit: 5, row_limit_b: 9 }, 5, 5, 'the chart'],
  ['below its limit, resampled', 0, { row_limit: 3 }, 2, 5, null],
  ['at its limit, resampled', 0, { row_limit: 3 }, 3, 5, 'the chart'],
  ['cut by the pane', 0, { row_limit: 1500 }, 1500, 1500, 'this pane'],
  ['cut by the pane, resampled', 0, { row_limit: 3 }, 2, 1500, 'this pane'],
])(
  'the row count only warns about a limit that was reached: %s (query %i)',
  async (_, index, limits, sqlRowcount, rowcount, limitReached) => {
    getChartMetadataRegistry().registerValue(
      VizType.MixedTimeseries,
      new ChartMetadata({ name: 'Mixed', thumbnail: '', queryObjectCount: 2 }),
    );
    const props = createResultsPaneOnDashboardProps({
      sliceId: 236,
      vizType: VizType.MixedTimeseries,
    });
    const queryFormData = { ...props.queryFormData, ...limits };
    const result = {
      colnames: ['genre'],
      coltypes: [1],
      data: Array.from({ length: rowcount }, (__, i) => ({ genre: `${i}` })),
      rowcount,
      sql_rowcount: sqlRowcount,
    };
    const queriesResponse = [result, result];
    // Only one of the two tabs, because jsdom can't show both grids at once
    const Tab = () =>
      useResultsPane({ ...props, queryFormData, queriesResponse })[index];
    render(<Tab />, { useRedux: true });

    await userEvent.hover(await screen.findByTestId('row-count-label'));
    const tooltip = await screen
      .findByRole('tooltip', undefined, { timeout: 500 })
      .catch(() => null);
    if (limitReached) {
      expect(tooltip).toHaveTextContent(`for ${limitReached} was reached`);
    } else {
      expect(tooltip).toBeNull();
    }
  },
);

test('requests the rows of a server-paginated table, whose chart holds a single page', async () => {
  mockedGetChartDataRequest.mockReset();
  mockedGetChartDataRequest.mockResolvedValue({
    json: {
      result: [
        {
          colnames: ['genre'],
          coltypes: [1],
          data: [{ genre: 'Action' }, { genre: 'Horror' }, { genre: 'Drama' }],
          rowcount: 3,
        },
      ],
    },
  });
  const props = createResultsPaneOnDashboardProps({
    sliceId: 209,
    queriesResponse: [
      {
        colnames: ['genre'],
        coltypes: [1],
        data: [{ genre: 'Action' }],
        rowcount: 1,
      },
      { colnames: ['rowcount'], coltypes: [0], data: [{ rowcount: 3 }] },
    ],
  });

  render(
    <ResultsPaneOnDashboard
      {...props}
      queryFormData={{ ...props.queryFormData, server_pagination: true }}
    />,
    { useRedux: true },
  );

  expect(await screen.findByText('3 rows')).toBeVisible();
  expect(screen.getByText('Drama')).toBeVisible();
  expect(mockedGetChartDataRequest).toHaveBeenCalledTimes(1);
});

test.each([
  ['finishes', 'before'],
  ['fails', 'before'],
  ['finishes', 'after'],
  ['fails', 'after'],
])(
  'only shows the latest request when an earlier one %s %s it',
  async (outcome, order) => {
    const requests: {
      resolve: (genre: string) => void;
      reject: (error: Error) => void;
    }[] = [];
    mockedGetChartDataRequest.mockReset();
    mockedGetChartDataRequest.mockImplementation(
      () =>
        new Promise((resolve, reject) => {
          requests.push({
            resolve: genre =>
              resolve({
                json: {
                  result: [
                    {
                      colnames: ['genre'],
                      coltypes: [1],
                      data: [{ genre }],
                      rowcount: 1,
                    },
                  ],
                },
              }),
            reject,
          });
        }),
    );
    const props = createResultsPaneOnDashboardProps({ sliceId: 210 });
    const { rerender } = render(<ResultsPaneOnDashboard {...props} />, {
      useRedux: true,
    });
    rerender(
      <ResultsPaneOnDashboard
        {...props}
        queryFormData={{ ...props.queryFormData, row_limit: 5 }}
      />,
    );
    expect(requests).toHaveLength(2);
    if (order === 'after') {
      await act(async () => requests[1].resolve('New'));
    }

    await act(async () => {
      if (outcome === 'finishes') requests[0].resolve('Old');
      else requests[0].reject(new Error('Too slow'));
      // Reading the error of a failed request takes a few more ticks.
      await new Promise(resolve => {
        setTimeout(resolve, 0);
      });
    });
    if (order === 'before') {
      expect(screen.getByTestId('loading-indicator')).toBeInTheDocument();
      requests[1].resolve('New');
    }
    expect(await screen.findByText('New')).toBeVisible();
    expect(screen.queryByText('Old')).not.toBeInTheDocument();
  },
);

// Explore with the results of a server-paginated table open. As on the server,
// each row limit, search, sort and filter has a cache entry of its own.
const setupServerPaginatedTable = async (sliceId: number) => {
  let genre = 'Old';
  const serverCache = new Map<string, string>();
  mockedGetChartDataRequest.mockReset();
  mockedGetChartDataRequest.mockImplementation(
    async ({ formData, ownState, force }) => {
      const key = JSON.stringify([
        formData.row_limit,
        omit(ownState, ['currentPage', 'pageSize']),
      ]);
      if (force || !serverCache.has(key)) serverCache.set(key, genre);
      return {
        json: {
          result: [
            {
              colnames: ['genre'],
              coltypes: [1],
              data: [{ genre: serverCache.get(key) }],
              rowcount: 1,
            },
          ],
        },
      };
    },
  );
  mockedGetDatasourceSamples.mockReset();
  mockedGetDatasourceSamples.mockResolvedValue({
    data: [{ genre: 'Sample' }],
    colnames: ['genre'],
    coltypes: [1],
    rowcount: 1,
  });

  const createChartData = (isCached = false): Partial<DataTablesPaneProps> => ({
    chartStatus: 'success',
    queriesResponse: [
      {
        colnames: ['genre'],
        coltypes: [1],
        data: [{ genre: 'One page' }],
        rowcount: 1,
        is_cached: isCached || null,
      },
      { colnames: ['rowcount'], coltypes: [0], data: [{ rowcount: 3 }] },
    ],
  });
  const props = createDataTablesPaneProps(sliceId);
  const initialFormData = { ...props.queryFormData, server_pagination: true };
  let updateChart: (chart: Partial<DataTablesPaneProps>) => void = () => {};
  let setForce: (force: boolean) => void = () => {};
  const Explore = () => {
    const [chart, setChart] = useState<Partial<DataTablesPaneProps>>(() => ({
      ...createChartData(),
      ownState: { currentPage: 0, pageSize: 10 },
    }));
    const chartFormData = chart.queryFormData ?? initialFormData;
    const [queryFormData, setQueryFormData] = useState(chartFormData);
    useEffect(() => {
      setQueryFormData(chartFormData);
    }, [chartFormData]);
    const [queryForce, setQueryForce] = useState(false);
    updateChart = change => setChart(prev => ({ ...prev, ...change }));
    setForce = setQueryForce;
    return (
      <DataTablesPane
        {...props}
        {...chart}
        queryFormData={queryFormData}
        queryForce={queryForce}
        setForceQuery={setQueryForce}
      />
    );
  };

  localStorage.clear();
  render(<Explore />, { useRedux: true });
  await userEvent.click(screen.getByText('Results'));
  expect(await screen.findByText('Old')).toBeInTheDocument();

  const update = (chart: Partial<DataTablesPaneProps>) =>
    act(async () => updateChart(chart));
  // Explore can pass a new form data object even if its content is the same. The
  // pane gets it one render after the query started.
  const startLoading = (controls?: JsonObject) =>
    update({
      chartStatus: 'loading',
      queryFormData: cloneDeep({ ...initialFormData, ...controls }),
    });
  // What the user does in the chart, or its "Update chart" button without any
  // change. Explore passes the state on before the query starts, and the query
  // is not forced even if a Force refresh came right before it.
  const startQuery = async (ownState?: JsonObject, controls?: JsonObject) => {
    genre = 'New';
    act(() => setForce(false));
    if (ownState) {
      await update({
        ownState: { pageSize: 10, currentPage: 0, ...ownState },
      });
    }
    await startLoading(controls);
  };
  return {
    startQuery,
    // The table then writes its state as Explore converted it, which gives the
    // sorted column another `id` than sorting it did.
    turnPage: (
      sortBy?: { key: string; desc: boolean },
      controls?: JsonObject,
    ) =>
      startQuery(
        {
          currentPage: 1,
          columnOrder: ['genre'],
          agGridFilterModel: {},
          chartState: { currentPage: 1 },
          clientView: { rows: [], columns: [], count: 0 },
          lastFilteredColumn: 'genre',
          lastFilteredInputPosition: 'first',
          ...(sortBy && { sortBy: [{ id: sortBy.key, ...sortBy }] }),
        },
        controls,
      ),
    startForceRefresh: async () => {
      genre = 'New';
      act(() => setForce(true));
      await startLoading();
    },
    finishQuery: (isCached?: boolean) => update(createChartData(isCached)),
    stopQuery: () => update({ chartStatus: 'stopped' }),
    selectRowLimit: async (from: string, to: string) => {
      await userEvent.click(screen.getByText(from));
      await userEvent.click(await screen.findByText(to));
    },
  };
};

test.each<[string, number, boolean]>([
  ['Results', 211, false],
  ['Samples', 212, false],
  // With async queries, the chart reads even forced data from the cache.
  ['Results', 220, true],
])(
  'Force refresh with the %s tab open renews the results of a server-paginated table (chart %i, from the cache: %s)',
  async (tab, sliceId, isCached) => {
    const { startForceRefresh, finishQuery } =
      await setupServerPaginatedTable(sliceId);
    await userEvent.click(screen.getByText('Samples'));
    expect(await screen.findByText('Sample')).toBeInTheDocument();
    await userEvent.click(screen.getByText(tab));

    await startForceRefresh();
    await finishQuery(isCached);
    if (tab === 'Samples') await userEvent.click(screen.getByText('Results'));

    expect(await screen.findByText('New')).toBeInTheDocument();
    expect(screen.queryByText('Old')).not.toBeInTheDocument();
    expect(mockedGetChartDataRequest).toHaveBeenCalledTimes(2);
  },
);

test('Force refresh renews the results of a server-paginated table for every row limit', async () => {
  const { startForceRefresh, finishQuery, selectRowLimit } =
    await setupServerPaginatedTable(213);
  await selectRowLimit('1k rows', '5k rows');
  expect(await screen.findByText('Old')).toBeInTheDocument();

  await startForceRefresh();
  await finishQuery();
  expect(await screen.findByText('New')).toBeInTheDocument();

  await selectRowLimit('5k rows', '1k rows');
  expect(await screen.findByText('New')).toBeInTheDocument();
  expect(mockedGetChartDataRequest).toHaveBeenCalledTimes(4);
});

test.each<[string, number, JsonObject | undefined]>([
  ['searched', 215, { searchText: 'Hor', searchColumn: 'genre' }],
  ['sorted', 216, { sortBy: [{ key: 'genre', desc: true }] }],
  [
    'filtered by a column',
    217,
    { agGridSimpleFilters: [{ col: 'genre', op: 'ILIKE', val: 'Hor%' }] },
  ],
  ['updated without a change', 218, undefined],
])(
  'requests the results of a server-paginated table again when it is %s',
  async (_, sliceId, ownState) => {
    const { startQuery, turnPage, finishQuery } =
      await setupServerPaginatedTable(sliceId);
    await turnPage();
    await finishQuery();
    expect(mockedGetChartDataRequest).toHaveBeenCalledTimes(1);

    await startQuery(ownState);
    await finishQuery();

    expect(await screen.findByText('New')).toBeInTheDocument();
    expect(screen.queryByText('Old')).not.toBeInTheDocument();
    expect(mockedGetChartDataRequest).toHaveBeenCalledTimes(2);
  },
);

test('requests the results again when the user comes back after a failed request', async () => {
  const { startQuery, finishQuery } = await setupServerPaginatedTable(234);
  mockedGetChartDataRequest.mockRejectedValueOnce(new Error('Too slow'));
  await startQuery();
  await finishQuery();
  expect(await screen.findByText('Failed to load results')).toBeInTheDocument();

  await userEvent.click(screen.getByText('Samples'));
  await userEvent.click(screen.getByText('Results'));

  expect(await screen.findByText('New')).toBeInTheDocument();
  expect(mockedGetChartDataRequest).toHaveBeenCalledTimes(3);
});

test('uses the server cache for the results when the chart did', async () => {
  const { startQuery, finishQuery, selectRowLimit } =
    await setupServerPaginatedTable(219);
  await startQuery();
  await finishQuery(true);
  await selectRowLimit('1k rows', '5k rows');

  await waitFor(() =>
    expect(mockedGetChartDataRequest).toHaveBeenCalledTimes(3),
  );
  expect(
    mockedGetChartDataRequest.mock.calls.map(([{ force }]) => force),
  ).toEqual([true, false, false]);
});

test('ignores results that were requested before the chart got new data', async () => {
  const { startQuery, finishQuery, selectRowLimit } =
    await setupServerPaginatedTable(221);
  let finishRequest: (response: unknown) => void = () => {};
  mockedGetChartDataRequest.mockImplementationOnce(
    () =>
      new Promise(resolve => {
        finishRequest = resolve;
      }),
  );
  await selectRowLimit('1k rows', '5k rows');
  await userEvent.click(screen.getByText('Samples'));
  await startQuery();
  await finishQuery();
  await act(async () =>
    finishRequest({
      json: {
        result: [
          { colnames: ['genre'], coltypes: [1], data: [{ genre: 'Late' }] },
        ],
      },
    }),
  );

  await userEvent.click(screen.getByText('Results'));
  expect(await screen.findByText('New')).toBeInTheDocument();
  expect(screen.queryByText('Late')).not.toBeInTheDocument();
});

test('ignores results that were requested before the chart got all of its rows', async () => {
  const { startForceRefresh, startQuery, finishQuery } =
    await setupServerPaginatedTable(233);
  let finishRequest: (response: unknown) => void = () => {};
  mockedGetChartDataRequest.mockImplementationOnce(
    () =>
      new Promise(resolve => {
        finishRequest = resolve;
      }),
  );
  await startForceRefresh();
  await finishQuery();
  // Without server pagination, the results are the data of the chart.
  await startQuery(undefined, { server_pagination: false });
  await finishQuery();
  expect(await screen.findByText('One page')).toBeInTheDocument();

  await act(async () =>
    finishRequest({
      json: {
        result: [
          { colnames: ['genre'], coltypes: [1], data: [{ genre: 'Late' }] },
        ],
      },
    }),
  );
  expect(screen.getByText('One page')).toBeInTheDocument();
  expect(screen.queryByText('Late')).not.toBeInTheDocument();
});

test('a stopped refresh keeps the results and does not force the next request', async () => {
  const { startForceRefresh, stopQuery, startQuery, finishQuery } =
    await setupServerPaginatedTable(214);
  await startForceRefresh();
  await stopQuery();
  expect(await screen.findByText('Old')).toBeInTheDocument();
  expect(mockedGetChartDataRequest).toHaveBeenCalledTimes(1);

  await startQuery();
  await finishQuery(true);
  await waitFor(() =>
    expect(mockedGetChartDataRequest).toHaveBeenCalledTimes(2),
  );
  expect(mockedGetChartDataRequest).toHaveBeenLastCalledWith(
    expect.objectContaining({ force: false }),
  );
});

test('a stopped query with a changed control is not requested for the results', async () => {
  const { startQuery, stopQuery, finishQuery, selectRowLimit } =
    await setupServerPaginatedTable(227);
  const changed = { time_range: 'Last year' };
  const getRequestedFormData = () =>
    mockedGetChartDataRequest.mock.calls.map(([{ formData }]) => formData);
  await startQuery(undefined, changed);
  await stopQuery();
  expect(await screen.findByText('Old')).toBeInTheDocument();
  expect(getRequestedFormData()).toHaveLength(1);

  // The chart still shows the data of the query before it.
  await selectRowLimit('1k rows', '5k rows');
  await waitFor(() => expect(getRequestedFormData()).toHaveLength(2));
  expect(getRequestedFormData()[1]).not.toMatchObject(changed);

  await startQuery(undefined, changed);
  await finishQuery();
  await waitFor(() => expect(getRequestedFormData()).toHaveLength(3));
  expect(getRequestedFormData()[2]).toMatchObject(changed);
});

test("leaves the grid's own copy of the header filters out of the request", async () => {
  const { startQuery, finishQuery } = await setupServerPaginatedTable(228);
  const filters = { agGridHavingClause: 'Total Visits = 20' };
  await startQuery({
    ...filters,
    agGridFilterModel: {
      'Total Visits': { filterType: 'number', type: 'equals', filter: 20 },
    },
  });
  await finishQuery();

  await waitFor(() =>
    expect(mockedGetChartDataRequest).toHaveBeenCalledTimes(2),
  );
  const [, [{ ownState }]] = mockedGetChartDataRequest.mock.calls;
  expect(ownState).toMatchObject(filters);
  expect(ownState).not.toHaveProperty('agGridFilterModel');
});

test.each<[string, number, boolean[], JsonObject | undefined]>([
  ['shows', 229, [true, true], undefined],
  ['shows', 237, [true, false], undefined],
  ['shows', 238, [false, false], undefined],
  // The older answer can come from the cache that the newer request skips.
  ['does not show', 239, [false, true], undefined],
  [
    'does not show',
    230,
    [true, true],
    { searchText: 'Hor', searchColumn: 'genre' },
  ],
])(
  '%s the results of a request that a newer one overtook, until that one answers (chart %i, forced: %s, state: %s)',
  async (expected, sliceId, isForced, ownState) => {
    const { startForceRefresh, startQuery, finishQuery } =
      await setupServerPaginatedTable(sliceId);
    const requests: ((genre: string) => void)[] = [];
    mockedGetChartDataRequest.mockImplementation(
      () =>
        new Promise(resolve => {
          requests.push(genre =>
            resolve({
              json: {
                result: [
                  { colnames: ['genre'], coltypes: [1], data: [{ genre }] },
                ],
              },
            }),
          );
        }),
    );
    const updateChart = async (force: boolean, state?: JsonObject) => {
      if (force && !state) await startForceRefresh();
      else await startQuery(state);
      await finishQuery(!force);
    };
    await updateChart(isForced[0]);
    await updateChart(isForced[1], ownState);
    expect(
      mockedGetChartDataRequest.mock.calls.slice(1).map(([{ force }]) => force),
    ).toEqual(isForced);

    await act(async () => requests[0]('First'));
    const isShown = expected === 'shows';
    expect(screen.queryAllByText('First')).toHaveLength(isShown ? 1 : 0);
    expect(screen.queryAllByRole('status', { name: 'Loading' })).toHaveLength(
      isShown ? 0 : 1,
    );

    await act(async () => requests[1]('Second'));
    expect(await screen.findByText('Second')).toBeInTheDocument();
    expect(screen.queryByText('First')).not.toBeInTheDocument();
  },
);

test('a second Force refresh renews the results while the first one still requests them', async () => {
  const { startForceRefresh, finishQuery } =
    await setupServerPaginatedTable(222);
  let finishRequest: (response: unknown) => void = () => {};
  mockedGetChartDataRequest.mockImplementationOnce(
    () =>
      new Promise(resolve => {
        finishRequest = resolve;
      }),
  );
  await startForceRefresh();
  await finishQuery(true);
  expect(mockedGetChartDataRequest).toHaveBeenCalledTimes(2);

  await startForceRefresh();
  await act(async () =>
    finishRequest({
      json: {
        result: [
          { colnames: ['genre'], coltypes: [1], data: [{ genre: 'First' }] },
        ],
      },
    }),
  );
  // With async queries, the chart reads even forced data from the cache.
  await finishQuery(true);

  expect(await screen.findByText('New')).toBeInTheDocument();
  expect(screen.queryByText('First')).not.toBeInTheDocument();
  expect(
    mockedGetChartDataRequest.mock.calls.map(([{ force }]) => force),
  ).toEqual([true, true, true]);
});

test('Force refresh renews the results after a page turn was stopped', async () => {
  const { startForceRefresh, turnPage, stopQuery, finishQuery } =
    await setupServerPaginatedTable(225);
  // The request after the first refresh is still running at the second one.
  mockedGetChartDataRequest.mockImplementationOnce(() => new Promise(() => {}));
  await startForceRefresh();
  await finishQuery();
  await turnPage();
  await stopQuery();
  expect(mockedGetChartDataRequest).toHaveBeenCalledTimes(2);

  await startForceRefresh();
  await finishQuery();

  expect(await screen.findByText('New')).toBeInTheDocument();
  expect(mockedGetChartDataRequest).toHaveBeenCalledTimes(3);
});

test.each<[string, number, boolean]>([
  ['a sorted table', 223, false],
  ['a Force refresh', 224, true],
])(
  'turning a page keeps the running request for the results of %s',
  async (_, sliceId, isForced) => {
    const { startForceRefresh, startQuery, turnPage, finishQuery } =
      await setupServerPaginatedTable(sliceId);
    const sortBy = { key: 'genre', desc: true };
    let finishRequest: (response: unknown) => void = () => {};
    mockedGetChartDataRequest.mockImplementationOnce(
      () =>
        new Promise(resolve => {
          finishRequest = resolve;
        }),
    );
    if (isForced) await startForceRefresh();
    else await startQuery({ sortBy: [{ id: '0', ...sortBy }] });
    await finishQuery();
    expect(mockedGetChartDataRequest).toHaveBeenCalledTimes(2);

    await turnPage(isForced ? undefined : sortBy);
    await finishQuery();
    expect(mockedGetChartDataRequest).toHaveBeenCalledTimes(2);

    await act(async () =>
      finishRequest({
        json: {
          result: [
            {
              colnames: ['genre'],
              coltypes: [1],
              data: [{ genre: 'Renewed' }],
            },
          ],
        },
      }),
    );
    expect(await screen.findByText('Renewed')).toBeInTheDocument();
    expect(mockedGetChartDataRequest).toHaveBeenCalledTimes(2);
  },
);

test('turning a page with a changed control renews the results', async () => {
  const { turnPage, finishQuery } = await setupServerPaginatedTable(226);
  await turnPage(undefined, { time_range: 'Last year' });
  await finishQuery();

  expect(await screen.findByText('New')).toBeInTheDocument();
  expect(mockedGetChartDataRequest).toHaveBeenCalledTimes(2);
  expect(mockedGetChartDataRequest).toHaveBeenLastCalledWith(
    expect.objectContaining({ force: true }),
  );
});

test('renders an empty (0 rows) result from reused data without an API call', async () => {
  mockedGetChartDataRequest.mockReset();
  const props = createResultsPaneOnDashboardProps({
    sliceId: 205,
    queriesResponse: [
      { colnames: ['genre'], coltypes: [1], data: [], rowcount: 0 },
    ],
  });

  render(<ResultsPaneOnDashboard {...props} />, { useRedux: true });

  expect(await screen.findByText('0 rows')).toBeVisible();
  expect(mockedGetChartDataRequest).not.toHaveBeenCalled();
});

test('clears the force-query flag when reusing Redux data', async () => {
  mockedGetChartDataRequest.mockReset();
  const props = createResultsPaneOnDashboardProps({
    sliceId: 206,
    queryForce: true,
    queriesResponse: [
      {
        colnames: ['genre'],
        coltypes: [1],
        data: [{ genre: 'Action' }],
        rowcount: 1,
      },
    ],
  });
  const setForceQuery = jest.fn();

  render(<ResultsPaneOnDashboard {...props} setForceQuery={setForceQuery} />, {
    useRedux: true,
  });

  await waitFor(() => expect(setForceQuery).toHaveBeenCalledWith(false));
  expect(mockedGetChartDataRequest).not.toHaveBeenCalled();
});

test('preserves multiline formatting in results errors', async () => {
  mockedGetChartDataRequest.mockRejectedValue(
    new Error('Query failed\nCheck the datasource'),
  );
  const props = createResultsPaneOnDashboardProps({ sliceId: 208 });

  render(<ResultsPaneOnDashboard {...props} />, { useRedux: true });

  expect(await screen.findByText('Failed to load results')).toBeVisible();
  const errorDescription = screen.getByText(
    'Query failed Check the datasource',
  );
  expect(errorDescription.textContent).toBe(
    'Query failed\nCheck the datasource',
  );
  expect(errorDescription).toHaveStyle({ whiteSpace: 'pre-wrap' });
});
