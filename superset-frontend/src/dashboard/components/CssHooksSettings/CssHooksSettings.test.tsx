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
  fireEvent,
  render,
  screen,
  userEvent,
} from 'spec/helpers/testing-library';
import type { LayoutItem } from 'src/dashboard/types';
import CssHooksSettings from '.';

const layout = {
  'TAB-sales': {
    id: 'TAB-sales',
    type: 'TAB',
    children: [],
    meta: { text: 'Sales', cssId: 'sales', cssClass: 'region' },
  },
  'CHART-costs': {
    id: 'CHART-costs',
    type: 'CHART',
    children: [],
    meta: { chartId: 1, cssId: 'costs' },
  },
};

const setup = () => {
  const updateComponents = jest.fn();
  const onParentEvent = jest.fn();
  render(
    // eslint-disable-next-line jsx-a11y/no-static-element-interactions
    <div
      onClick={onParentEvent}
      onFocus={onParentEvent}
      onKeyDown={onParentEvent}
    >
      <CssHooksSettings
        component={layout['TAB-sales'] as unknown as LayoutItem}
        updateComponents={updateComponents}
      />
    </div>,
    {
      useRedux: true,
      initialState: {
        dashboardLayout: { past: [], present: layout, future: [] },
        dashboardInfo: {
          metadata: {
            native_filter_configuration: [
              { id: 'NATIVE_FILTER-1', cssId: 'country' },
            ],
          },
        },
      },
    },
  );
  return { updateComponents, onParentEvent };
};

const openSettings = () =>
  userEvent.click(screen.getByRole('button', { name: 'CSS ID and classes' }));

test('changes the ID and removes emptied classes', async () => {
  const { updateComponents } = setup();

  await openSettings();
  const id = screen.getByRole('textbox', { name: 'CSS ID' });
  expect(id).toHaveValue('sales');
  await userEvent.clear(id);
  await userEvent.type(id, 'revenue');
  await userEvent.clear(screen.getByRole('textbox', { name: 'CSS classes' }));
  await userEvent.click(screen.getByRole('button', { name: 'Apply' }));

  expect(updateComponents).toHaveBeenCalledWith({
    'TAB-sales': {
      ...layout['TAB-sales'],
      meta: { text: 'Sales', cssId: 'revenue' },
    },
  });
});

test.each(['costs', 'country', 'CHART-costs'])(
  'rejects the ID %s, used elsewhere on the dashboard',
  async usedId => {
    const { updateComponents } = setup();

    await openSettings();
    const id = screen.getByRole('textbox', { name: 'CSS ID' });
    await userEvent.clear(id);
    await userEvent.type(id, usedId);

    expect(
      screen.getByText('This ID is already used on this dashboard.'),
    ).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Apply' })).toBeDisabled();
    expect(updateComponents).not.toHaveBeenCalled();
  },
);

test('keeps events in the settings away from the grid and tab bar', async () => {
  const { onParentEvent } = setup();

  await openSettings();
  onParentEvent.mockClear();
  const id = screen.getByRole('textbox', { name: 'CSS ID' });
  fireEvent.focus(id);
  fireEvent.click(id);
  fireEvent.keyDown(id, { key: 'Backspace' });

  expect(onParentEvent).not.toHaveBeenCalled();
});
