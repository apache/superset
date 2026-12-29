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
  act,
  screen,
  render,
  waitFor,
  userEvent,
} from 'spec/helpers/testing-library';
import { setupAGGridModules } from '@superset-ui/core/components/ThemedAgGridReact';
import { getChartDataRequest } from 'src/components/Chart/chartAction';
import { ResultsPaneOnDashboard } from '../components';
import { createResultsPaneOnDashboardProps } from './fixture';

// Mocked so each test can assert whether the results branch hit the network.
jest.mock('src/components/Chart/chartAction', () => ({
  getChartDataRequest: jest.fn(),
}));

const mockedGetChartDataRequest = getChartDataRequest as jest.Mock;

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
