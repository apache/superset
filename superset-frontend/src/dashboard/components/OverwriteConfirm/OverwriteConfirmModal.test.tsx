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
import thunk from 'redux-thunk';
import createMockStore from 'redux-mock-store';
import fetchMock from 'fetch-mock';
import { mockAllIsIntersecting } from 'react-intersection-observer/test-utils';

import { fireEvent, render, waitFor } from 'spec/helpers/testing-library';
import { overwriteConfirmMetadata } from 'spec/fixtures/mockDashboardState';
import {
  useDashboardInfoStore,
  useDashboardStateStore,
} from 'src/dashboard/stores';
import type { DashboardInfo } from 'src/dashboard/types';
import OverwriteConfirmModal from './OverwriteConfirmModal';

const middlewares = [thunk];
const mockStore = createMockStore(middlewares);

jest.mock('react-diff-viewer-continued', () => () => (
  <div data-test="mock-diff-viewer" />
));

test('renders diff viewer when it contains overwriteConfirmMetadata', async () => {
  const { queryByText, findAllByTestId } = render(
    <OverwriteConfirmModal
      overwriteConfirmMetadata={overwriteConfirmMetadata}
    />,
    {
      useRedux: true,
      store: mockStore(),
    },
  );
  expect(queryByText('Confirm overwrite')).toBeInTheDocument();
  const diffViewers = await findAllByTestId('mock-diff-viewer');
  expect(diffViewers).toHaveLength(
    overwriteConfirmMetadata.overwriteConfirmItems.length,
  );
});

test('requests update dashboard api when save button is clicked', async () => {
  const updateDashboardEndpoint = `glob:*/api/v1/dashboard/${overwriteConfirmMetadata.dashboardId}`;
  const fetchDatasetsEndpoint = `glob:*/api/v1/dashboard/${overwriteConfirmMetadata.dashboardId}/datasets`;

  // mock fetch datasets
  fetchMock.get(fetchDatasetsEndpoint, []);

  fetchMock.put(
    updateDashboardEndpoint,
    {
      id: overwriteConfirmMetadata.dashboardId,
      last_modified_time: +new Date(),
      result: overwriteConfirmMetadata.data,
    },
    { name: updateDashboardEndpoint },
  );
  const dashboardInfo = { metadata: {} } as DashboardInfo;
  useDashboardInfoStore.setState({ dashboardInfo });
  // Seed the confirm metadata so we can assert the save flow clears it.
  useDashboardStateStore.setState({ overwriteConfirmMetadata });
  const store = mockStore({
    dashboardLayout: { present: {} },
    dashboardFilters: {},
    dashboardInfo,
    charts: {},
  });
  const { findByTestId } = render(
    <OverwriteConfirmModal
      overwriteConfirmMetadata={overwriteConfirmMetadata}
    />,
    {
      useRedux: true,
      store,
    },
  );
  const saveButton = await findByTestId('overwrite-confirm-save-button');
  expect(fetchMock.callHistory.calls(updateDashboardEndpoint)).toHaveLength(0);
  fireEvent.click(saveButton);
  expect(fetchMock.callHistory.calls(updateDashboardEndpoint)).toHaveLength(0);
  mockAllIsIntersecting(true);
  fireEvent.click(saveButton);
  await waitFor(() =>
    expect(
      fetchMock.callHistory.calls(updateDashboardEndpoint)?.[0]?.options?.body,
    ).toEqual(JSON.stringify(overwriteConfirmMetadata.data)),
  );
  // A successful save clears the confirm metadata in the Zustand state store
  // (previously a SET_OVERRIDE_CONFIRM Redux dispatch, now a direct store write).
  await waitFor(() =>
    expect(
      useDashboardStateStore.getState().overwriteConfirmMetadata,
    ).toBeUndefined(),
  );
});
