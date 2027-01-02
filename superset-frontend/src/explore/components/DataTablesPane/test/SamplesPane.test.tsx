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
import fetchMock from 'fetch-mock';
import { act, render, userEvent, waitFor } from 'spec/helpers/testing-library';
import { setupAGGridModules } from '@superset-ui/core/components/ThemedAgGridReact';
import * as chartActions from 'src/components/Chart/chartAction';
import { SamplesPane } from '../components';
import { createSamplesPaneProps } from './fixture';

beforeAll(() => {
  setupAGGridModules();
});

fetchMock.post(
  'end:/datasource/samples?force=false&datasource_type=table&datasource_id=34&per_page=100&page=1',
  {
    result: {
      data: [],
      colnames: [],
      coltypes: [],
    },
  },
);

fetchMock.post(
  'end:/datasource/samples?force=true&datasource_type=table&datasource_id=35&per_page=100&page=1',
  {
    result: {
      data: [
        { __timestamp: 1230768000000, genre: 'Action' },
        { __timestamp: 1230768000010, genre: 'Horror' },
      ],
      colnames: ['__timestamp', 'genre'],
      coltypes: [2, 1],
      rowcount: 2,
      sql_rowcount: 2,
    },
  },
);

fetchMock.post(
  'end:/datasource/samples?force=false&datasource_type=table&datasource_id=36&per_page=100&page=1',
  400,
);

fetchMock.post(
  'end:/datasource/samples?force=false&datasource_type=table&datasource_id=40&per_page=100&page=1',
  {
    status: 400,
    body: {
      message:
        'Hive requires a partition filter for this table. Add a filter and try again.',
    },
  },
);

// A 200 response that carries no `result` payload, as reported in #36840.
fetchMock.post(
  'end:/datasource/samples?force=false&datasource_type=table&datasource_id=37&per_page=100&page=1',
  {},
);

// A 200 whose result carries rows but omits `rowcount`.
fetchMock.post(
  'end:/datasource/samples?force=false&datasource_type=table&datasource_id=38&per_page=100&page=1',
  {
    result: {
      data: [
        { __timestamp: 1230768000000, genre: 'Action' },
        { __timestamp: 1230768000010, genre: 'Horror' },
      ],
      colnames: ['__timestamp', 'genre'],
      coltypes: [2, 1],
    },
  },
);

// A partitioned dataset: the backend skipped COUNT(*) and reports that rows
// exist past this page instead of an exact total.
fetchMock.post(
  'end:/datasource/samples?force=false&datasource_type=table&datasource_id=39&per_page=100&page=1',
  {
    result: {
      data: [
        { __timestamp: 1230768000000, genre: 'Action' },
        { __timestamp: 1230768000010, genre: 'Horror' },
      ],
      colnames: ['__timestamp', 'genre'],
      coltypes: [2, 1],
      rowcount: 2,
      total_count: 2,
      total_count_is_lower_bound: true,
    },
  },
);

const setForceQuery = jest.fn();

afterAll(() => {
  fetchMock.clearHistory().removeRoutes();
  jest.resetAllMocks();
});

test('render', async () => {
  const props = createSamplesPaneProps({ datasourceId: 34 });
  const { findByText } = render(
    <SamplesPane {...props} setForceQuery={setForceQuery} />,
  );
  expect(
    await findByText('No samples were returned for this dataset'),
  ).toBeVisible();
  await waitFor(() => {
    expect(setForceQuery).toHaveBeenCalledTimes(0);
  });
});

test('error response', async () => {
  const props = createSamplesPaneProps({
    datasourceId: 36,
  });
  const { findByText, findByRole } = render(<SamplesPane {...props} />, {
    useRedux: true,
  });

  // The error is now rendered inside an Alert component, with a clear
  // headline message and the raw error text as the description.
  expect(await findByRole('alert')).toBeVisible();
  expect(await findByText('Failed to load samples')).toBeVisible();
  const errorDescription = await findByText('Error: Bad request');
  expect(errorDescription).toHaveStyle({ whiteSpace: 'pre-wrap' });
});

test('Samples renders a readable Hive strict-mode error', async () => {
  const { findByRole, queryByText } = render(
    <SamplesPane {...createSamplesPaneProps({ datasourceId: 40 })} />,
    { useRedux: true },
  );
  expect(await findByRole('alert')).toHaveTextContent(
    'Hive requires a partition filter',
  );
  expect(queryByText(/TExecuteStatementResp/)).not.toBeInTheDocument();
});

test('force query, render', async () => {
  const props = createSamplesPaneProps({
    datasourceId: 35,
    queryForce: true,
  });
  const { queryByText } = render(
    <SamplesPane {...props} setForceQuery={setForceQuery} />,
    {
      useRedux: true,
    },
  );

  await waitFor(() => {
    expect(setForceQuery).toHaveBeenCalledTimes(1);
  });
  expect(queryByText('2 rows')).toBeVisible();
  expect(queryByText('Action')).toBeVisible();
  expect(queryByText('Horror')).toBeVisible();
});

test('renders the empty state when the response carries no result payload', async () => {
  const props = createSamplesPaneProps({ datasourceId: 37 });
  const { findByText, queryByRole } = render(<SamplesPane {...props} />, {
    useRedux: true,
  });

  expect(
    await findByText('No samples were returned for this dataset'),
  ).toBeVisible();
  // The pane should not leak an internal TypeError through the error alert.
  expect(queryByRole('alert')).not.toBeInTheDocument();
});

test('reloads rows when the Samples tab returns with the same chart query', async () => {
  const props = createSamplesPaneProps({ datasourceId: 38 });
  const { findByText, rerender } = render(<SamplesPane {...props} />, {
    useRedux: true,
  });
  expect(await findByText('Action')).toBeVisible();
  rerender(<div />);
  rerender(<SamplesPane {...props} />);
  expect(await findByText('Action')).toBeVisible();
});

test('clearing the shared force flag keeps the pending forced sample request', async () => {
  const props = createSamplesPaneProps({ datasourceId: 35, queryForce: true });
  const samples = jest.spyOn(chartActions, 'getDatasourceSamples');
  try {
    const { findByText, rerender } = render(<SamplesPane {...props} />, {
      useRedux: true,
    });
    rerender(
      <SamplesPane {...props} queryForce={false} setForceQuery={jest.fn()} />,
    );
    expect(samples).toHaveBeenCalledTimes(1);
    expect(await findByText('Action')).toBeVisible();
  } finally {
    samples.mockRestore();
  }
});

test.each([
  { event: 'dataset switch', force: false },
  { event: 'forced refresh', force: true },
])('a late response cannot replace rows after a $event', async ({ force }) => {
  let finish: () => void;
  const pending = new Promise<void>(resolve => {
    finish = resolve;
  });
  const samples = jest
    .spyOn(chartActions, 'getDatasourceSamples')
    .mockImplementationOnce(async () => {
      await pending;
      return { data: [] };
    });
  try {
    const props = createSamplesPaneProps({ datasourceId: 35 });
    const { findByText, queryByText, rerender } = render(
      <SamplesPane {...props} />,
      {
        useRedux: true,
      },
    );
    const next = force
      ? { ...props, queryForce: true }
      : createSamplesPaneProps({ datasourceId: 38 });
    rerender(<SamplesPane {...next} />);
    expect(samples.mock.calls.map(([, , forced]) => forced)).toEqual([
      false,
      force,
    ]);
    expect(await findByText('Action')).toBeVisible();
    await act(async () => {
      finish();
      await pending;
    });
    expect(queryByText('Action')).toBeVisible();
  } finally {
    samples.mockRestore();
  }
});

test('counts the returned rows when the response omits rowcount', async () => {
  const props = createSamplesPaneProps({ datasourceId: 38 });
  const { findByText, queryByText } = render(<SamplesPane {...props} />, {
    useRedux: true,
  });

  expect(await findByText('Action')).toBeVisible();
  // Falling back to 0 here would label a populated table as "0 rows".
  expect(queryByText('0 rows')).not.toBeInTheDocument();
  expect(queryByText('2 rows')).toBeVisible();
});

test('labels the row count as a lower bound when the total is not exact', async () => {
  const props = createSamplesPaneProps({ datasourceId: 39 });
  const { findByText, queryByText } = render(<SamplesPane {...props} />, {
    useRedux: true,
  });

  expect(await findByText('Action')).toBeVisible();
  expect(queryByText('2+ rows')).toBeVisible();
  expect(queryByText('2 rows')).not.toBeInTheDocument();
});

const SAMPLES_41 = 'glob:*/datasource/samples?*datasource_id=41*';
const NO_ROWS = { result: { data: [], colnames: [], coltypes: [] } };

const samplesUrl = async (dashboardId?: number) => {
  fetchMock.post(SAMPLES_41, NO_ROWS, { name: 'samples-41' });
  try {
    const props = createSamplesPaneProps({ datasourceId: 41 });
    render(<SamplesPane {...props} dashboardId={dashboardId} />, {
      useRedux: true,
    });
    await waitFor(() =>
      expect(fetchMock.callHistory.calls('samples-41')).toHaveLength(1),
    );
    const [request] = fetchMock.callHistory.calls('samples-41');
    expect(JSON.parse(String(request.options.body))).toEqual(
      expect.any(Object),
    );
    return request.url;
  } finally {
    fetchMock.removeRoute('samples-41');
    fetchMock.clearHistory();
  }
};

test('the samples request names the dashboard when given one', async () => {
  expect(await samplesUrl(7)).toContain('dashboard_id=7');
});

test('the samples request names no dashboard without one', async () => {
  expect(await samplesUrl()).not.toContain('dashboard_id');
});

test('finds samples by the date in a time column', async () => {
  fetchMock.post('glob:*/datasource/samples?*datasource_id=42*', {
    result: {
      data: [
        { ds: Date.UTC(2003, 10, 15), genre: 'Action' },
        { ds: Date.UTC(2004, 0, 15), genre: 'Horror' },
      ],
      colnames: ['ds', 'genre'],
      coltypes: [2, 1],
      rowcount: 2,
    },
  });
  const props = createSamplesPaneProps({ datasourceId: 42 });
  const { findByText, getByPlaceholderText, getByText, queryByText } = render(
    <SamplesPane {...props} />,
    { useRedux: true },
  );
  expect(await findByText('Action')).toBeVisible();

  await userEvent.type(getByPlaceholderText('Search'), '2004');

  await waitFor(() => expect(queryByText('Action')).not.toBeInTheDocument(), {
    timeout: 5000,
  });
  expect(getByText('Horror')).toBeVisible();
});
