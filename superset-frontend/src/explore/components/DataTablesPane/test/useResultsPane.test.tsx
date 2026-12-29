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
import {
  act,
  screen,
  render,
  waitFor,
  userEvent,
} from 'spec/helpers/testing-library';
import { setupAGGridModules } from '@superset-ui/core/components/ThemedAgGridReact';
import {
  getChartDataRequest,
  getDatasourceSamples,
} from 'src/components/Chart/chartAction';
import { DataTablesPane } from '..';
import { ResultsPaneOnDashboard } from '../components';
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

test('reuse path honors the effective row limit (slices Redux data, no extra query)', async () => {
  mockedGetChartDataRequest.mockReset();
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
  expect(screen.getByText('Horror')).toBeVisible();
  expect(screen.queryByText('Comedy')).not.toBeInTheDocument();
  expect(screen.queryByText('Sci-Fi')).not.toBeInTheDocument();
  expect(screen.getByText('2 rows')).toBeVisible();
  expect(mockedGetChartDataRequest).not.toHaveBeenCalled();

  await userEvent.hover(screen.getByText('2 rows'));
  expect(await screen.findByRole('tooltip')).toHaveTextContent(
    'The row limit set for the chart was reached',
  );
});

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

test.each(['finishes', 'fails'])(
  'keeps loading when an earlier request %s before the latest one',
  async outcome => {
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

    await act(async () => {
      if (outcome === 'finishes') requests[0].resolve('Old');
      else requests[0].reject(new Error('Too slow'));
      // Reading the error of a failed request takes a few more ticks.
      await new Promise(resolve => {
        setTimeout(resolve, 0);
      });
    });
    expect(screen.getByTestId('loading-indicator')).toBeInTheDocument();

    requests[1].resolve('New');
    expect(await screen.findByText('New')).toBeVisible();
    expect(screen.queryByText('Old')).not.toBeInTheDocument();
  },
);

// Explore with the results of a server-paginated table open. As on the server,
// the rows of each row limit have a cache entry of their own.
const setupServerPaginatedTable = async (sliceId: number) => {
  let genre = 'Old';
  const serverCache = new Map<number, string>();
  mockedGetChartDataRequest.mockReset();
  mockedGetChartDataRequest.mockImplementation(async ({ formData, force }) => {
    const limit = formData.row_limit;
    if (force || !serverCache.has(limit)) serverCache.set(limit, genre);
    return {
      json: {
        result: [
          {
            colnames: ['genre'],
            coltypes: [1],
            data: [{ genre: serverCache.get(limit) }],
            rowcount: 1,
          },
        ],
      },
    };
  });
  mockedGetDatasourceSamples.mockReset();
  mockedGetDatasourceSamples.mockResolvedValue({
    data: [{ genre: 'Sample' }],
    colnames: ['genre'],
    coltypes: [1],
    rowcount: 1,
  });

  const loadPage = (page: number): Partial<DataTablesPaneProps> => ({
    chartStatus: 'success',
    queriesResponse: [
      {
        colnames: ['genre'],
        coltypes: [1],
        data: [{ genre: `Page ${page}` }],
        rowcount: 1,
      },
      { colnames: ['rowcount'], coltypes: [0], data: [{ rowcount: 3 }] },
    ],
  });
  const props = createDataTablesPaneProps(sliceId);
  const queryFormData = { ...props.queryFormData, server_pagination: true };
  let updateChart: (chart: Partial<DataTablesPaneProps>) => void = () => {};
  let setForce: (force: boolean) => void = () => {};
  const Explore = () => {
    const [chart, setChart] = useState(() => loadPage(1));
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
  return {
    startForceRefresh: async () => {
      genre = 'New';
      act(() => setForce(true));
      await update({ chartStatus: 'loading' });
    },
    finishQuery: (page = 1) => update(loadPage(page)),
    stopQuery: () => update({ chartStatus: 'stopped' }),
    selectRowLimit: async (from: string, to: string) => {
      await userEvent.click(screen.getByText(from));
      await userEvent.click(await screen.findByText(to));
    },
  };
};

test.each([
  ['Results', 211],
  ['Samples', 212],
])(
  'Force refresh with the %s tab open renews the results of a server-paginated table',
  async (tab, sliceId) => {
    const { startForceRefresh, finishQuery } =
      await setupServerPaginatedTable(sliceId);
    await userEvent.click(screen.getByText('Samples'));
    expect(await screen.findByText('Sample')).toBeInTheDocument();
    await userEvent.click(screen.getByText(tab));

    await startForceRefresh();
    await finishQuery();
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

test('a stopped refresh and another page keep the results of a server-paginated table', async () => {
  const { startForceRefresh, stopQuery, finishQuery } =
    await setupServerPaginatedTable(214);
  await startForceRefresh();
  await stopQuery();
  expect(await screen.findByText('Old')).toBeInTheDocument();
  expect(mockedGetChartDataRequest).toHaveBeenCalledTimes(1);

  await startForceRefresh();
  await finishQuery();
  expect(await screen.findByText('New')).toBeInTheDocument();
  await finishQuery(2);
  expect(screen.getByText('New')).toBeInTheDocument();
  expect(mockedGetChartDataRequest).toHaveBeenCalledTimes(2);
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
