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
import type { FC } from 'react';
import {
  act,
  fireEvent,
  render,
  screen,
  userEvent,
} from 'spec/helpers/testing-library';
import emptyDashboardLayout from 'src/dashboard/fixtures/emptyDashboardLayout';
import TabsRenderer from '../TabsRenderer';
import ActualTab from './Tab';

const Tab = ActualTab as unknown as FC<Record<string, unknown>>;

const renderTabs = (focusedTab?: string) => {
  const tab = (id: string, index: number) => ({
    key: id,
    closeIcon: <span />,
    label: (
      <Tab
        id={id}
        parentId="TABS-1"
        depth={2}
        index={index}
        renderType="RENDER_TAB"
        component={{ id, type: 'TAB', children: [], meta: { text: id } }}
        parentComponent={{
          id: 'TABS-1',
          type: 'TABS',
          children: ['TAB-1', 'TAB-2'],
          meta: {},
        }}
        editMode
        isFocused={id === focusedTab}
        filters={{}}
        dashboardId={1}
        updateComponents={jest.fn()}
        setDirectPathToChild={jest.fn()}
      />
    ),
  });
  render(
    <>
      <TabsRenderer
        tabItems={[tab('TAB-1', 0), tab('TAB-2', 1)]}
        editMode
        renderHoverMenu={false}
        handleDeleteComponent={jest.fn()}
        tabsComponent={{ id: 'TABS-1' }}
        activeKey="TAB-1"
        tabIds={['TAB-1', 'TAB-2']}
        handleClickTab={jest.fn()}
        handleEdit={jest.fn()}
      />
      <button type="button">After</button>
    </>,
    {
      useRedux: true,
      useDnd: true,
      initialState: {
        dashboardLayout: {
          past: [],
          present: emptyDashboardLayout,
          future: [],
        },
      },
    },
  );
};

// A browser renders between the two focus events of one move; jsdom doesn't.
const moveFocus = (from: HTMLElement, to: HTMLElement) => {
  act(() => to.focus());
  fireEvent.focusOut(from);
  fireEvent.focusIn(to);
};

test('focus stays on the title of the active tab in edit mode', () => {
  renderTabs();
  const [tab] = screen.getAllByRole('tab');
  const [title] = screen.getAllByTestId('textarea-editable-title-input');
  act(() => tab.focus());
  moveFocus(tab, title);

  expect(title).toHaveFocus();
});

test('focus stays in the URL name field of the tab settings', async () => {
  renderTabs();
  const [tab] = screen.getAllByRole('tab');
  const [settings] = screen.getAllByRole('button', { name: 'Tab settings' });
  await userEvent.click(settings);
  const urlName = await screen.findByRole('textbox', { name: 'URL name' });
  act(() => tab.focus());
  moveFocus(tab, urlName);

  expect(urlName).toHaveFocus();
});

test('the tab bar scrolls back only after the focus leaves its controls', async () => {
  renderTabs();
  const [title] = screen.getAllByTestId('textarea-editable-title-input');
  const [settings, otherSettings] = screen.getAllByRole('button', {
    name: 'Tab settings',
  });
  const tabBar = title.closest('.ant-tabs-nav-wrap') as HTMLElement;
  await userEvent.click(settings);
  const urlName = await screen.findByRole('textbox', { name: 'URL name' });
  act(() => title.focus());
  tabBar.scrollLeft = 300;

  act(() => otherSettings.focus());
  expect(tabBar.scrollLeft).toBe(300);
  act(() => urlName.focus());
  expect(tabBar.scrollLeft).toBe(300);
  act(() => screen.getByRole('button', { name: 'After' }).focus());
  expect(tabBar.scrollLeft).toBe(0);
});

test('the tab bar scrolls back when the focus is lost, unless a popover is open', async () => {
  renderTabs();
  const [title] = screen.getAllByTestId('textarea-editable-title-input');
  const [settings] = screen.getAllByRole('button', { name: 'Tab settings' });
  const tabBar = title.closest('.ant-tabs-nav-wrap') as HTMLElement;
  act(() => title.focus());
  tabBar.scrollLeft = 300;

  fireEvent.blur(title);
  expect(tabBar.scrollLeft).toBe(300);
  act(() => title.blur());
  expect(tabBar.scrollLeft).toBe(0);

  await userEvent.click(settings);
  await screen.findByRole('textbox', { name: 'URL name' });
  tabBar.scrollLeft = 300;
  act(() => settings.blur());
  expect(tabBar.scrollLeft).toBe(300);
});

test('the title of the active tab takes the focus without scrolling the tab bar', () => {
  const focus = jest.spyOn(HTMLElement.prototype, 'focus');
  renderTabs('TAB-1');

  expect(
    screen.getAllByTestId('textarea-editable-title-input')[0],
  ).toHaveFocus();
  expect(focus.mock.calls).toEqual([[{ preventScroll: true }]]);
  focus.mockRestore();
});
