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
  createStore,
  fireEvent,
  render,
  screen,
} from 'spec/helpers/testing-library';
import reducerIndex from 'spec/helpers/reducerIndex';
import {
  saveDashboardRequest,
  setCopyRefreshAdjust,
} from 'src/dashboard/actions/dashboardState';
import type { RootState } from 'src/dashboard/types';
import { SAVE_TYPE_NEWDASHBOARD_ADJUSTED } from 'src/dashboard/util/constants';
import CopyRefreshAdjustConfirm from '.';

jest.mock('src/dashboard/actions/dashboardState', () => ({
  ...jest.requireActual('src/dashboard/actions/dashboardState'),
  saveDashboardRequest: jest.fn(() => ({ type: 'MOCK_SAVE_DASHBOARD' })),
}));

const policy = {
  auto_refresh_allowed: true,
  minimum_refresh_interval: 60,
  maximum_refresh_interval: 21600,
};
const fittedPolicy = { ...policy, maximum_refresh_interval: 3600 };
const copyRefreshAdjustMetadata = {
  dashboardId: 13,
  data: {
    dashboard_title: 'Sales [copy]',
    metadata: {
      color_scheme: 'supersetColors',
      auto_refresh_policy: policy,
      refresh_frequency: 21600,
    },
  },
  adjustments: [
    {
      field: 'json_metadata.auto_refresh_policy.maximum_refresh_interval',
      old: 21600,
      new: 3600,
    },
    { field: 'json_metadata.refresh_frequency', old: 21600, new: 3600 },
  ],
  settings: { auto_refresh_policy: fittedPolicy, refresh_frequency: 3600 },
  changed: false,
};

const setup = (changed = false) => {
  const store = createStore(
    {
      dashboardState: {
        copyRefreshAdjustMetadata: { ...copyRefreshAdjustMetadata, changed },
      },
    },
    reducerIndex,
  );
  render(<CopyRefreshAdjustConfirm />, { store });
  const pending = () =>
    (store.getState() as unknown as RootState).dashboardState
      .copyRefreshAdjustMetadata;
  return { pending };
};

afterEach(() => {
  jest.clearAllMocks();
});

test('renders nothing until a copy needs its refresh settings adjusted', () => {
  render(<CopyRefreshAdjustConfirm />, {
    useRedux: true,
    initialState: { dashboardState: {} },
  });
  expect(
    screen.queryByRole('button', { name: 'Adjust and copy' }),
  ).not.toBeInTheDocument();
});

test('says why and lists the changes the copy needs', async () => {
  setup();
  expect(
    await screen.findByText('Adjust refresh settings?'),
  ).toBeInTheDocument();
  expect(
    screen.getByText(
      "The copy's refresh settings don't fit the admin's current refresh limits. Saving the copy makes these changes:",
    ),
  ).toBeInTheDocument();
  expect(screen.getAllByRole('listitem').map(item => item.textContent)).toEqual(
    [
      'Longest interval: 6 hours → 1 hour',
      'Default refresh frequency: 6 hours → 1 hour',
    ],
  );
  expect(
    screen.getByText(
      'The original dashboard is not changed. Adjust and copy to save the copy with these changes, or cancel to copy nothing.',
    ),
  ).toBeInTheDocument();
  expect(
    screen.queryByText(/changed since you reviewed/),
  ).not.toBeInTheDocument();
});

test('labels a shortest interval change', async () => {
  const store = createStore(
    {
      dashboardState: {
        copyRefreshAdjustMetadata: {
          ...copyRefreshAdjustMetadata,
          adjustments: [
            {
              field:
                'json_metadata.auto_refresh_policy.minimum_refresh_interval',
              old: 60,
              new: 300,
            },
          ],
        },
      },
    },
    reducerIndex,
  );
  render(<CopyRefreshAdjustConfirm />, { store });
  expect(
    await screen.findByText('Shortest interval: 1 minute → 5 minutes'),
  ).toBeInTheDocument();
});

test('says when the list changed since the last review', async () => {
  setup(true);
  expect(
    await screen.findByText(
      'The changes needed changed since you reviewed them. Review the new list.',
    ),
  ).toBeInTheDocument();
});

test('copies with the settings within the limits on confirm', async () => {
  const { pending } = setup();
  fireEvent.click(
    await screen.findByRole('button', { name: 'Adjust and copy' }),
  );
  expect(saveDashboardRequest).toHaveBeenCalledWith(
    {
      dashboard_title: 'Sales [copy]',
      metadata: {
        color_scheme: 'supersetColors',
        auto_refresh_policy: fittedPolicy,
        refresh_frequency: 3600,
      },
    },
    13,
    SAVE_TYPE_NEWDASHBOARD_ADJUSTED,
  );
  expect(pending()).toBeUndefined();
});

test('copies nothing on cancel', async () => {
  const { pending } = setup();
  fireEvent.click(await screen.findByRole('button', { name: 'Cancel' }));
  expect(saveDashboardRequest).not.toHaveBeenCalled();
  expect(pending()).toBeUndefined();
});

test('clears the confirmation through its action', () => {
  expect(setCopyRefreshAdjust(undefined)).toEqual({
    type: 'SET_COPY_REFRESH_ADJUST',
    copyRefreshAdjustMetadata: undefined,
  });
});
