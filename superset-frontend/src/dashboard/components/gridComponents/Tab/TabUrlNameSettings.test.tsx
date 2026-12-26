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
import { render, screen, userEvent } from 'spec/helpers/testing-library';
import { useDashboardLayoutStore } from 'src/dashboard/stores';
import type { DashboardLayout, LayoutItem } from 'src/dashboard/types';
import TabUrlNameSettings from './TabUrlNameSettings';

const layout = {
  ROOT_ID: { type: 'ROOT', children: ['TABS-top'] },
  'TABS-top': { type: 'TABS', children: ['TAB-regions', 'TAB-sales'] },
  'TAB-regions': {
    id: 'TAB-regions',
    type: 'TAB',
    children: ['TABS-nested'],
    meta: { text: 'Regions' },
  },
  'TAB-sales': {
    id: 'TAB-sales',
    type: 'TAB',
    children: [],
    meta: { text: 'Sales' },
  },
  'TABS-nested': { type: 'TABS', children: ['TAB-emea'] },
  'TAB-emea': {
    id: 'TAB-emea',
    type: 'TAB',
    children: [],
    meta: { text: 'EMEA', urlName: 'emea' },
  },
};

const setup = (tabId: keyof typeof layout) => {
  const updateComponents = jest.fn();
  useDashboardLayoutStore.setState({
    layout: layout as unknown as DashboardLayout,
  });
  render(
    <TabUrlNameSettings
      component={layout[tabId] as unknown as LayoutItem}
      updateComponents={updateComponents}
    />,
    { useRedux: true },
  );
  return updateComponents;
};

test('changes the URL name and keeps the previous one working', async () => {
  const updateComponents = setup('TAB-emea');

  await userEvent.click(screen.getByRole('button', { name: 'Tab settings' }));
  expect(
    screen.getByText('Links to this tab use ?active_tabs=regions/emea'),
  ).toBeInTheDocument();
  const input = screen.getByRole('textbox', { name: 'URL name' });
  await userEvent.clear(input);
  await userEvent.type(input, 'europe');
  expect(
    screen.getByText('Links to this tab use ?active_tabs=regions/europe'),
  ).toBeInTheDocument();
  await userEvent.click(screen.getByRole('button', { name: 'Apply' }));

  expect(updateComponents).toHaveBeenCalledWith({
    'TAB-emea': expect.objectContaining({
      meta: {
        text: 'EMEA',
        urlName: 'europe',
        previousUrlNames: ['emea'],
      },
    }),
  });
});

test('rejects a URL name used by a sibling tab or in the wrong format', async () => {
  const updateComponents = setup('TAB-sales');

  await userEvent.click(screen.getByRole('button', { name: 'Tab settings' }));
  const input = screen.getByRole('textbox', { name: 'URL name' });
  await userEvent.clear(input);
  await userEvent.type(input, 'regions');
  expect(
    screen.getByText('Another tab at this level already uses this URL name.'),
  ).toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Apply' })).toBeDisabled();

  await userEvent.clear(input);
  await userEvent.type(input, 'Sales Q3');
  expect(
    screen.getByText(
      'Use lowercase letters, numbers and single hyphens, up to 64 characters.',
    ),
  ).toBeInTheDocument();
  expect(updateComponents).not.toHaveBeenCalled();
});
