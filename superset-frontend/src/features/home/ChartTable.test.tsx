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
import { mockUserSubjectsBootstrapData } from 'spec/helpers/mockBootstrapData';
import {
  fireEvent,
  render,
  screen,
  userEvent,
  waitFor,
} from 'spec/helpers/testing-library';
import { VizType } from '@superset-ui/core';
import fetchMock from 'fetch-mock';
import { act } from 'react';
import handleResourceExport from 'src/utils/export';
import { LocalStorageKeys } from 'src/utils/localStorageHelpers';
import ChartTable from './ChartTable';

// Mock the export module
jest.mock('src/utils/export', () => ({
  __esModule: true,
  default: jest.fn(),
}));

jest.mock('src/utils/getBootstrapData', () =>
  mockUserSubjectsBootstrapData([2]),
);

const mockExport = handleResourceExport as jest.MockedFunction<
  typeof handleResourceExport
>;

const chartsEndpoint = 'glob:*/api/v1/chart/?*';
const chartsInfoEndpoint = 'glob:*/api/v1/chart/_info*';
const chartFavoriteStatusEndpoint = 'glob:*/api/v1/chart/favorite_status*';

const mockCharts = Array.from({ length: 3 }).map((_, i) => ({
  changed_on_utc: new Date().toISOString(),
  created_by: 'super user',
  id: i,
  slice_name: `cool chart ${i}`,
  url: 'url',
  viz_type: VizType.Bar,
  datasource_title: `ds${i}`,
  thumbnail_url: '',
  editors: [{ id: 2, label: 'Admin User', type: 1 }],
}));

fetchMock.get(
  chartsEndpoint,
  {
    result: mockCharts,
  },
  { name: chartsEndpoint },
);

fetchMock.get(chartsInfoEndpoint, {
  permissions: ['can_add', 'can_write', 'can_delete', 'can_export'],
});

fetchMock.get(chartFavoriteStatusEndpoint, {
  result: [],
});

const mockedProps = {
  addDangerToast: jest.fn(),
  addSuccessToast: jest.fn(),
  user: {
    userId: '2',
  },
  mine: [],
  otherTabData: [],
  otherTabFilters: [],
  otherTabTitle: 'Other',
  showThumbnails: false,
};

const otherTabProps = {
  ...mockedProps,
  otherTabData: mockCharts,
};

const mineTabProps = {
  ...mockedProps,
  mine: mockCharts,
};

const renderOptions = {
  useRedux: true,
  useRouter: true,
};

const renderChartTable = (props: any) =>
  // Use of act here prevents an error about state updates inside tests
  act(async () => {
    render(<ChartTable {...props} />, renderOptions);
  });

beforeEach(() => {
  window.localStorage.removeItem(LocalStorageKeys.HomepageChartFilter);
});

test('renders with EmptyState if no data present', async () => {
  await renderChartTable(mockedProps);
  expect(screen.getAllByRole('tab')).toHaveLength(3);
  expect(screen.getByText(/nothing here yet/i)).toBeInTheDocument();
});

test('fetches chart favorites and renders chart cards', async () => {
  await renderChartTable(mockedProps);
  await userEvent.click(screen.getByText(/favorite/i));
  await waitFor(() => {
    expect(
      fetchMock.callHistory.calls(chartFavoriteStatusEndpoint),
    ).toHaveLength(1);
    expect(screen.getAllByText(/cool chart/i)).toHaveLength(3);
  });
});

test('renders other tab by default', async () => {
  await renderChartTable(otherTabProps);
  expect(screen.getAllByText(/cool chart/i)).toHaveLength(3);
});

test('renders mine tab on click', async () => {
  await renderChartTable(mineTabProps);
  await userEvent.click(screen.getByText(/mine/i));
  await waitFor(() => {
    expect(screen.getAllByText(/cool chart/i)).toHaveLength(3);
  });
});

test('handles chart export with correct ID and shows spinner', async () => {
  let finishExport: (() => void) | undefined;
  mockExport.mockImplementation(
    (resource: string, ids: number[], done: () => void) =>
      new Promise<void>(resolve => {
        finishExport = () => {
          done();
          resolve();
        };
      }),
  );

  await renderChartTable(mineTabProps);

  // Click Mine tab to see charts
  await userEvent.click(screen.getByText(/mine/i));

  await waitFor(() => {
    expect(screen.getAllByText(/cool chart/i)).toHaveLength(3);
  });

  // Find and click the more options button for the first chart
  const moreButtons = screen.getAllByRole('img', { name: /more/i });
  await userEvent.click(moreButtons[0]);

  // Wait for dropdown menu
  await waitFor(() => {
    expect(screen.getByText('Export')).toBeInTheDocument();
  });

  const exportOption = screen.getByText('Export');
  await userEvent.click(exportOption);

  // Verify spinner appears during export
  await waitFor(() => {
    expect(screen.getByRole('status')).toBeInTheDocument();
  });

  // Verify the export was called with correct parameters
  expect(mockExport).toHaveBeenCalledWith('chart', [0], expect.any(Function));

  await act(async () => finishExport?.());

  // Wait for export to complete and spinner to disappear
  await waitFor(
    () => {
      expect(screen.queryByRole('status')).not.toBeInTheDocument();
    },
    { timeout: 3000 },
  );
});

test('refreshes other tab data after deleting a chart', async () => {
  fetchMock.removeRoute(chartsEndpoint);
  fetchMock.get(
    chartsEndpoint,
    {
      result: mockCharts.slice(1),
      count: mockCharts.length - 1,
    },
    { name: chartsEndpoint },
  );
  fetchMock.delete('glob:*/api/v1/chart/0', {
    message: 'Chart deleted',
  });

  const onActivityRefresh = jest.fn();
  await renderChartTable({
    ...otherTabProps,
    otherTabTitle: 'All',
    onActivityRefresh,
  });

  expect(screen.getByText('cool chart 0')).toBeInTheDocument();

  const refreshCallsBeforeDelete =
    fetchMock.callHistory.calls(chartsEndpoint).length;

  const moreButtons = screen.getAllByRole('img', { name: /more/i });
  await userEvent.click(moreButtons[0]);

  await userEvent.click(await screen.findByText('Delete'));

  const deleteInput = screen.getByTestId('delete-modal-input');
  await userEvent.type(deleteInput, 'DELETE');
  await userEvent.click(screen.getByTestId('modal-confirm-button'));

  await waitFor(() => {
    expect(
      fetchMock.callHistory.calls(/api\/v1\/chart\/0/, {
        method: 'DELETE',
      }),
    ).toHaveLength(1);
  });

  await waitFor(() => {
    expect(fetchMock.callHistory.calls(chartsEndpoint).length).toBe(
      refreshCallsBeforeDelete + 1,
    );
  });

  await waitFor(() => {
    expect(screen.queryByText('cool chart 0')).not.toBeInTheDocument();
  });

  expect(screen.getByText('cool chart 1')).toBeInTheDocument();
  expect(screen.getByText('cool chart 2')).toBeInTheDocument();
  expect(onActivityRefresh).toHaveBeenCalledTimes(1);
});

const deleteChartFromCard = async (index: number) => {
  const moreButtons = screen.getAllByRole('img', { name: /more/i });
  await userEvent.click(moreButtons[index]);
  await userEvent.click(await screen.findByText('Delete'));
  // Set the confirmation text in one change event: typing it key by key can
  // race the modal's autofocus and drop characters.
  fireEvent.change(screen.getByTestId('delete-modal-input'), {
    target: { value: 'DELETE' },
  });
  const confirmButton = screen.getByTestId('modal-confirm-button');
  await waitFor(() => expect(confirmButton).toBeEnabled());
  await userEvent.click(confirmButton);
};

test('notifies the Home activity feed after a chart delete succeeds', async () => {
  fetchMock.delete(
    'glob:*/api/v1/chart/1',
    { message: 'Chart deleted' },
    { name: 'delete-chart-1' },
  );
  const onActivityRefresh = jest.fn();

  await renderChartTable({
    ...otherTabProps,
    otherTabTitle: 'All',
    onActivityRefresh,
  });

  expect(onActivityRefresh).not.toHaveBeenCalled();
  await deleteChartFromCard(1);

  await waitFor(() => {
    expect(onActivityRefresh).toHaveBeenCalledTimes(1);
  });
});

test('refreshes recent activity only after a Mine tab chart delete completes', async () => {
  // Restore the full chart list the previous test replaced, and drop the
  // earlier delete route so this test's deferred delete is the one matched.
  fetchMock.removeRoute(chartsEndpoint);
  fetchMock.removeRoute('delete-chart-1');
  fetchMock.clearHistory();
  fetchMock.get(
    chartsEndpoint,
    { result: mockCharts },
    { name: chartsEndpoint },
  );
  let resolveDelete: (value: unknown) => void = () => {};
  fetchMock.delete(
    'glob:*/api/v1/chart/1',
    () =>
      new Promise(resolve => {
        resolveDelete = resolve;
      }),
  );

  const onActivityRefresh = jest.fn();
  await renderChartTable({ ...mineTabProps, onActivityRefresh });
  await userEvent.click(screen.getByText(/mine/i));
  await waitFor(() => {
    expect(screen.getAllByText(/cool chart/i)).toHaveLength(3);
  });
  onActivityRefresh.mockClear();

  await deleteChartFromCard(1);

  await waitFor(() => {
    expect(
      fetchMock.callHistory.calls(/api\/v1\/chart\/1/, { method: 'DELETE' }),
    ).toHaveLength(1);
  });
  expect(onActivityRefresh).not.toHaveBeenCalled();

  await act(async () => {
    resolveDelete({ message: 'Chart deleted' });
  });

  await waitFor(() => {
    expect(onActivityRefresh).toHaveBeenCalledTimes(1);
  });
});

test('does not notify the Home activity feed when a chart delete fails', async () => {
  fetchMock.delete('glob:*/api/v1/chart/2', 500);
  const onActivityRefresh = jest.fn();

  await renderChartTable({
    ...otherTabProps,
    otherTabTitle: 'All',
    onActivityRefresh,
  });

  await deleteChartFromCard(2);

  await waitFor(() => {
    expect(
      fetchMock.callHistory.calls(/api\/v1\/chart\/2/, { method: 'DELETE' }),
    ).toHaveLength(1);
  });
  // Let the rejected delete settle before asserting nothing was notified.
  await act(async () => {
    await new Promise(resolve => setTimeout(resolve, 50));
  });
  expect(onActivityRefresh).not.toHaveBeenCalled();
});

const userWithPermissions = (permissions: [string, string][]) => ({
  ...mockedProps.user,
  roles: { TestRole: permissions },
});

test('offers the create actions to a user who can write charts', async () => {
  await renderChartTable({
    ...mockedProps,
    user: userWithPermissions([['can_write', 'Chart']]),
  });

  // One in the section header, one in the empty state.
  expect(screen.getAllByRole('button', { name: /chart$/i })).toHaveLength(2);
  expect(screen.getByText('View All »')).toBeInTheDocument();
});

test('hides the create actions from a user who cannot write charts', async () => {
  await renderChartTable({
    ...mockedProps,
    user: userWithPermissions([
      ['can_read', 'Chart'],
      ['can_write', 'Dashboard'],
    ]),
  });

  expect(screen.getByText(/nothing here yet/i)).toBeInTheDocument();
  expect(
    screen.queryByRole('button', { name: /chart$/i }),
  ).not.toBeInTheDocument();
  expect(screen.getByText('View All »')).toBeInTheDocument();
});
