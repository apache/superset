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
import createMockStore from 'redux-mock-store';
import { render, waitFor } from 'spec/helpers/testing-library';
import { overwriteConfirmMetadata } from 'spec/fixtures/mockDashboardState';
import { useDashboardStateStore } from 'src/dashboard/stores';

import OverwriteConfirm from '.';

import './OverwriteConfirmModal';

const mockStore = createMockStore();

test('renders nothing without overwriteConfirmMetadata', () => {
  const { queryByText } = render(<OverwriteConfirm />, {
    useRedux: true,
    store: mockStore({ dashboardState: {} }),
  });
  expect(queryByText('Confirm overwrite')).not.toBeInTheDocument();
});

test('renders confirm modal on overwriteConfirmMetadata is provided', async () => {
  useDashboardStateStore.setState({ overwriteConfirmMetadata });
  const { queryByText } = render(<OverwriteConfirm />, {
    useRedux: true,
    store: mockStore({ dashboardState: {} }),
  });
  await waitFor(() =>
    expect(queryByText('Confirm overwrite')).toBeInTheDocument(),
  );
});
