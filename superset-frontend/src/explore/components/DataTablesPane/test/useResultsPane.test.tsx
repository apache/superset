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
  screen,
  render,
  waitFor,
  userEvent,
} from 'spec/helpers/testing-library';
import {
  setupAGGridModules,
  type AgGridContainerElement,
} from '@superset-ui/core/components/ThemedAgGridReact';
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

test('drops a server-side sort once the chart query changes', async () => {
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
    sliceId: 210,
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

  const { container, rerender } = render(
    <ResultsPaneOnDashboard {...props} />,
    { useRedux: true },
  );

  expect(await screen.findByText('Action')).toBeVisible();
  const header = await waitFor(() => {
    const label = container.querySelector('.ag-header-cell-label');
    expect(label).toBeInTheDocument();
    return label as HTMLElement;
  });
  await userEvent.click(header);
  expect(await screen.findByText('Western')).toBeInTheDocument();
  expect(mockedGetChartDataRequest).toHaveBeenCalledTimes(1);

  // The chart is re-run with a different query; its fresh result is reused
  // as is, without the previous query's sort.
  rerender(
    <ResultsPaneOnDashboard
      {...props}
      queryFormData={{ ...props.queryFormData, row_limit: 3 }}
      queriesResponse={[
        {
          colnames: ['genre'],
          coltypes: [1],
          data: [{ genre: 'Drama' }, { genre: 'Mystery' }],
          rowcount: 2,
        },
      ]}
    />,
  );

  expect(await screen.findByText('Drama')).toBeInTheDocument();
  expect(mockedGetChartDataRequest).toHaveBeenCalledTimes(1);
  // The dropped sort's arrow goes with it.
  await waitFor(() => {
    const api = container.querySelector<AgGridContainerElement>(
      '[data-themed-ag-grid]',
    )?._agGridApi;
    expect(api).toBeDefined();
    expect(
      api!.getColumnState().find(state => state.colId === 'genre')?.sort,
    ).toBeFalsy();
  });
});

test('keeps the search text when a server-side sort is dropped', async () => {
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
    sliceId: 211,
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

  const { container, rerender } = render(
    <ResultsPaneOnDashboard {...props} />,
    { useRedux: true },
  );

  expect(await screen.findByText('Action')).toBeVisible();
  const header = await waitFor(() => {
    const label = container.querySelector('.ag-header-cell-label');
    expect(label).toBeInTheDocument();
    return label as HTMLElement;
  });
  await userEvent.click(header);
  expect(await screen.findByText('Western')).toBeInTheDocument();
  await userEvent.type(screen.getByPlaceholderText('Search'), 'dra');

  rerender(
    <ResultsPaneOnDashboard
      {...props}
      queryFormData={{ ...props.queryFormData, row_limit: 3 }}
      queriesResponse={[
        {
          colnames: ['genre'],
          coltypes: [1],
          data: [{ genre: 'Drama' }, { genre: 'Mystery' }],
          rowcount: 2,
        },
      ]}
    />,
  );

  expect(await screen.findByText('Drama')).toBeInTheDocument();
  expect(screen.getByPlaceholderText('Search')).toHaveValue('dra');
});
