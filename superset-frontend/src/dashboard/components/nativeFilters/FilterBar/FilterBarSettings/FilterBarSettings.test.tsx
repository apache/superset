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
import { waitFor, render, screen, within } from 'spec/helpers/testing-library';
import userEvent from '@testing-library/user-event';
import { DashboardInfo, FilterBarOrientation } from 'src/dashboard/types';
import * as mockedMessageActions from 'src/components/MessageToasts/actions';
import FilterBarSettings from '.';

const initialState: { dashboardInfo: DashboardInfo } = {
  dashboardInfo: {
    id: 1,
    userId: '1',
    metadata: {
      native_filter_configuration: [{ id: 'test-filter' }],
      chart_configuration: {},
      global_chart_configuration: {
        scope: { rootPath: ['ROOT_ID'], excluded: [] },
        chartsInScope: [],
      },
      color_scheme: '',
      color_namespace: '',
      color_scheme_domain: [],
      label_colors: {},
      shared_label_colors: [],
      map_label_colors: {},
      cross_filters_enabled: false,
    },
    json_metadata: '',
    dash_edit_perm: true,
    filterBarOrientation: FilterBarOrientation.Vertical,
    common: {
      conf: {},
    },
    crossFiltersEnabled: true,
    created_on_delta_humanized: '',
    changed_on_delta_humanized: '',
    editors: [],
    last_modified_time: 0,
  },
};

const setup = (dashboardInfoOverride: Partial<DashboardInfo> = {}) =>
  waitFor(() =>
    render(<FilterBarSettings />, {
      useRedux: true,
      initialState: {
        ...initialState,
        dashboardInfo: {
          ...initialState.dashboardInfo,
          ...dashboardInfoOverride,
        },
      },
    }),
  );

beforeEach(() => {
  fetchMock.clearHistory().removeRoutes();
});

test('Dropdown trigger renders', async () => {
  await setup();
  expect(screen.getByLabelText('setting')).toBeVisible();
});

test('Dropdown trigger renders with dashboard edit permissions', async () => {
  await setup({
    dash_edit_perm: true,
  });
  expect(screen.getByRole('img', { name: 'setting' })).toBeInTheDocument();
});

test('Dropdown trigger does not render without dashboard edit permissions', async () => {
  await setup({
    dash_edit_perm: false,
  });

  expect(
    screen.queryByRole('img', { name: 'setting' }),
  ).not.toBeInTheDocument();
});

test('Popover shows cross-filtering option on by default', async () => {
  await setup();
  const settingsButton = screen.getByRole('button', {
    name: 'setting',
  });
  await userEvent.click(settingsButton);
  expect(screen.getByText('Enable cross-filtering')).toBeInTheDocument();
  expect(screen.getByRole('checkbox')).toBeChecked();
});

test('Can enable/disable cross-filtering', async () => {
  fetchMock.put('glob:*/api/v1/dashboard/1', {
    result: {
      json_metadata: JSON.stringify({
        ...initialState.dashboardInfo.metadata,
        cross_filters_enabled: false,
      }),
    },
  });
  await setup();
  const settingsButton = screen.getByRole('button', {
    name: 'setting',
  });
  await userEvent.click(settingsButton);
  const initialCheckbox = screen.getByRole('checkbox');
  expect(initialCheckbox).toBeChecked();

  await userEvent.click(initialCheckbox);

  await userEvent.click(screen.getByLabelText('setting'));
  expect(screen.getByRole('checkbox')).not.toBeChecked();
});

test('Popover opens with "Vertical" selected', async () => {
  await setup();
  const settingsButton = screen.getByRole('button', {
    name: 'setting',
  });
  await userEvent.click(settingsButton);
  await userEvent.hover(screen.getByText('Orientation of filter bar'));
  expect(await screen.findByText('Vertical (Left)')).toBeInTheDocument();
  expect(screen.getByText('Horizontal (Top)')).toBeInTheDocument();

  const verticalItem = screen.getByText('Vertical (Left)');
  expect(
    within(verticalItem.closest('li')!).getByLabelText('Selected'),
  ).toBeInTheDocument();
});

test('Popover opens with "Horizontal" selected', async () => {
  await setup({ filterBarOrientation: FilterBarOrientation.Horizontal });
  const settingsButton = screen.getByRole('button', {
    name: 'setting',
  });
  await userEvent.click(settingsButton);
  await userEvent.hover(screen.getByText('Orientation of filter bar'));
  expect(await screen.findByText('Vertical (Left)')).toBeInTheDocument();
  expect(screen.getByText('Horizontal (Top)')).toBeInTheDocument();

  const horizontalItem = screen.getByText('Horizontal (Top)');
  expect(
    within(horizontalItem.closest('li')!).getByLabelText('Selected'),
  ).toBeInTheDocument();
});

test('On selection change, send only the orientation and update checked value', async () => {
  fetchMock.put('glob:*/api/v1/dashboard/1', {
    result: {
      json_metadata: JSON.stringify({
        filter_bar_orientation: 'HORIZONTAL',
      }),
    },
  });

  await setup();

  const settingsButton = screen.getByRole('button', {
    name: 'setting',
  });
  await userEvent.click(settingsButton);
  await userEvent.hover(screen.getByText('Orientation of filter bar'));

  const verticalItem = await screen.findByText('Vertical (Left)');
  expect(
    within(verticalItem.closest('li')!).getByLabelText('Selected'),
  ).toBeInTheDocument();

  await userEvent.click(screen.getByText('Horizontal (Top)'));

  await userEvent.click(settingsButton);
  await userEvent.hover(screen.getByText('Orientation of filter bar'));

  const horizontalItem = await screen.findByText('Horizontal (Top)');
  expect(
    within(horizontalItem.closest('li')!).getByLabelText('Selected'),
  ).toBeInTheDocument();

  await waitFor(() =>
    expect(fetchMock.callHistory.lastCall()?.options?.body).toEqual(
      JSON.stringify({
        json_metadata: JSON.stringify({
          filter_bar_orientation: 'HORIZONTAL',
        }),
      }),
    ),
  );

  await waitFor(async () => {
    await userEvent.click(screen.getByRole('button', { name: 'setting' }));
    await userEvent.hover(screen.getByText('Orientation of filter bar'));
    const updatedHorizontalItem = screen.getByText('Horizontal (Top)');
    expect(
      within(updatedHorizontalItem.closest('li')!).getByLabelText('Selected'),
    ).toBeInTheDocument();
    expect(
      within(verticalItem.closest('li')!).queryByLabelText('Selected'),
    ).not.toBeInTheDocument();
  });
});

test('On failed request, restore previous selection', async () => {
  fetchMock.put(
    'glob:*/api/v1/dashboard/1',
    () => new Response('', { status: 400, statusText: 'Bad Request' }),
  );

  const dangerToastSpy = jest.spyOn(mockedMessageActions, 'addDangerToast');

  await setup();
  const SettingsIcon = screen.getByRole('img', { name: /setting/i });

  await userEvent.click(SettingsIcon);

  const orientationMenu = await screen.findByText('Orientation of filter bar');
  await userEvent.hover(orientationMenu);

  // Wait for menu items to be visible
  const verticalItem = await screen.findByText('Vertical (Left)');
  const horizontalItem = await screen.findByText('Horizontal (Top)');

  // Verify initial state
  expect(
    within(verticalItem.closest('li')!).getByLabelText('Selected'),
  ).toBeInTheDocument();
  expect(
    within(horizontalItem.closest('li')!).queryByLabelText('Selected'),
  ).not.toBeInTheDocument();

  // Click horizontal option
  await userEvent.click(horizontalItem);

  // Verify error toast
  await waitFor(() => {
    expect(dangerToastSpy).toHaveBeenCalledWith(
      'Sorry, there was an error saving this dashboard: Bad Request',
    );
  });

  // Reopen menu and verify selection rolled back
  await userEvent.click(SettingsIcon);
  await userEvent.hover(orientationMenu);

  // Wait for menu items and verify state
  await waitFor(() => {
    const verticalItemAfter = screen.getByText('Vertical (Left)');
    const horizontalItemAfter = screen.getByText('Horizontal (Top)');
    expect(
      within(verticalItemAfter.closest('li')!).getByLabelText('Selected'),
    ).toBeInTheDocument();
    expect(
      within(horizontalItemAfter.closest('li')!).queryByLabelText('Selected'),
    ).not.toBeInTheDocument();
  });
});

const PROHIBITED =
  'Auto-refresh isn\'t allowed on this dashboard. Set refresh frequency to "Don\'t refresh".';

const refusal = () =>
  new Response(
    JSON.stringify({
      errors: [
        {
          code: 'auto_refresh_prohibited',
          field: 'json_metadata.refresh_frequency',
          message: PROHIBITED,
        },
      ],
      message: { 'json_metadata.refresh_frequency': [PROHIBITED] },
    }),
    { status: 422, statusText: 'UNPROCESSABLE ENTITY' },
  );

test('Refused cross-filtering change shows the server reason and restores the checkbox', async () => {
  fetchMock.put('glob:*/api/v1/dashboard/1', refusal);
  const dangerToastSpy = jest.spyOn(mockedMessageActions, 'addDangerToast');

  await setup();
  await userEvent.click(screen.getByRole('button', { name: 'setting' }));
  await userEvent.click(screen.getByRole('checkbox'));

  await waitFor(() => {
    expect(dangerToastSpy).toHaveBeenCalledWith(
      `Sorry, there was an error saving this dashboard: ${PROHIBITED}`,
    );
  });
  await userEvent.click(screen.getByLabelText('setting'));
  expect(await screen.findByRole('checkbox')).toBeChecked();
});

test('Refused orientation change shows the server reason, not the status text', async () => {
  fetchMock.put('glob:*/api/v1/dashboard/1', refusal);
  const dangerToastSpy = jest.spyOn(mockedMessageActions, 'addDangerToast');

  await setup();
  await userEvent.click(screen.getByRole('img', { name: /setting/i }));
  await userEvent.hover(await screen.findByText('Orientation of filter bar'));
  await userEvent.click(await screen.findByText('Horizontal (Top)'));

  await waitFor(() => {
    expect(dangerToastSpy).toHaveBeenCalledWith(
      `Sorry, there was an error saving this dashboard: ${PROHIBITED}`,
    );
  });
});

test('restores the cross-filtering checkbox when saving fails', async () => {
  fetchMock.put('glob:*/api/v1/dashboard/1', 400);
  const dangerToastSpy = jest.spyOn(mockedMessageActions, 'addDangerToast');

  await setup();
  const settingsButton = screen.getByRole('button', { name: 'setting' });
  await userEvent.click(settingsButton);
  await userEvent.click(screen.getByRole('checkbox'));

  await waitFor(() =>
    expect(dangerToastSpy).toHaveBeenCalledWith(
      'Failed to save cross-filters setting',
    ),
  );

  await userEvent.click(settingsButton);
  expect(screen.getByRole('checkbox')).toBeChecked();

  // the next click must ask to disable cross-filtering again
  await userEvent.click(screen.getByRole('checkbox'));
  await waitFor(() => expect(fetchMock.callHistory.calls()).toHaveLength(2));
  expect(fetchMock.callHistory.lastCall()?.options?.body).toEqual(
    JSON.stringify({
      json_metadata: JSON.stringify({ cross_filters_enabled: false }),
    }),
  );
});
