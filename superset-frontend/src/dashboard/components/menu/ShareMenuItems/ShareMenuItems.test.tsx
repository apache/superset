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

import { Menu, MenuItem } from '@superset-ui/core/components/Menu';
import {
  render,
  screen,
  userEvent,
  waitFor,
} from 'spec/helpers/testing-library';
import * as copyTextToClipboard from 'src/utils/copy';
import fetchMock from 'fetch-mock';
import { ComponentProps } from 'react';
import {
  holdFilterKeyPublish,
  resetFilterKeyHold,
} from 'src/dashboard/util/sharedFilterStateHold';
import { useShareMenuItems, ShareMenuItemProps } from '.';

const spy = jest.spyOn(copyTextToClipboard, 'default');

const DASHBOARD_ID = '26';
const createProps = () => ({
  addDangerToast: jest.fn(),
  addSuccessToast: jest.fn(),
  url: `/superset/dashboard/${DASHBOARD_ID}`,
  copyMenuItemTitle: 'Copy dashboard URL',
  emailMenuItemTitle: 'Share dashboard by email',
  emailSubject: 'Superset dashboard COVID Vaccine Dashboard',
  emailBody: 'Check out this dashboard: ',
  dashboardId: DASHBOARD_ID,
  title: 'Test Dashboard',
  submenuKey: 'share',
});

const postDashboardPermalinkMockUrl = `http://localhost/api/v1/dashboard/${DASHBOARD_ID}/permalink`;

let hrefValue = '';
let locationSpy: jest.SpyInstance;

beforeEach(() => {
  jest.clearAllMocks();
  hrefValue = '';
  locationSpy = jest.spyOn(window, 'location', 'get').mockReturnValue({
    ...window.location,
    get href() {
      return hrefValue;
    },
    set href(v: string) {
      hrefValue = v;
    },
  } as Location);
  fetchMock.clearHistory().removeRoutes();
  fetchMock.post(
    postDashboardPermalinkMockUrl,
    { key: '123', url: 'http://localhost/superset/dashboard/p/123/' },
    { name: postDashboardPermalinkMockUrl },
  );
});

afterEach(() => {
  resetFilterKeyHold();
  locationSpy.mockRestore();
  window.featureFlags = {};
  fetchMock.clearHistory().removeRoutes();
});

const MenuWrapper = (
  props: ComponentProps<typeof Menu> & { shareProps: ShareMenuItemProps },
) => {
  const shareMenuItems = useShareMenuItems(props.shareProps);
  const menuItems: MenuItem[] = shareMenuItems ? [shareMenuItems] : [];
  return <Menu {...props} items={menuItems} />;
};

test('Should render menu items', () => {
  render(
    <MenuWrapper
      onClick={jest.fn()}
      selectable={false}
      data-test="main-menu"
      forceSubMenuRender
      shareProps={createProps()}
    />,
    { useRedux: true },
  );
  expect(screen.getByText('Copy dashboard URL')).toBeInTheDocument();
  expect(screen.getByText('Share dashboard by email')).toBeInTheDocument();
});

test('Click on "Copy dashboard URL" and succeed', async () => {
  spy.mockResolvedValue(undefined);
  const props = createProps();
  render(
    <MenuWrapper
      onClick={jest.fn()}
      selectable={false}
      data-test="main-menu"
      forceSubMenuRender
      shareProps={props}
    />,
    { useRedux: true },
  );

  await waitFor(() => {
    expect(spy).toHaveBeenCalledTimes(0);
    expect(props.addSuccessToast).toHaveBeenCalledTimes(0);
    expect(props.addDangerToast).toHaveBeenCalledTimes(0);
  });

  // forceSubMenuRender keeps the menu item in the DOM for querying even
  // though the submenu popup is visually closed (pointer-events: none), so
  // bypass user-event's pointer events check to click it directly.
  await userEvent.click(screen.getByText('Copy dashboard URL'), {
    pointerEventsCheck: 0,
  });

  await waitFor(async () => {
    expect(spy).toHaveBeenCalledTimes(1);
    const value = await spy.mock.calls[0][0]();
    expect(value).toBe('http://localhost/superset/dashboard/p/123/');
    expect(props.addSuccessToast).toHaveBeenCalledTimes(1);
    expect(props.addSuccessToast).toHaveBeenCalledWith('Copied to clipboard!');
    expect(props.addDangerToast).toHaveBeenCalledTimes(0);
  });
});

test("Copy dashboard URL warns when the opened link's filters failed to load", async () => {
  spy.mockResolvedValue(undefined);
  holdFilterKeyPublish('original-key');
  const props = createProps();
  render(
    <MenuWrapper
      onClick={jest.fn()}
      selectable={false}
      data-test="main-menu"
      forceSubMenuRender
      shareProps={props}
    />,
    { useRedux: true },
  );

  await userEvent.click(screen.getByText('Copy dashboard URL'), {
    pointerEventsCheck: 0,
  });

  await waitFor(() => {
    expect(props.addSuccessToast).toHaveBeenCalledWith('Copied to clipboard!');
    expect(props.addDangerToast).toHaveBeenCalledWith(
      'The filters from the link you opened could not be loaded, so this link shares the default view.',
    );
  });
});

test('Click on "Copy dashboard URL" and fail', async () => {
  spy.mockRejectedValue(undefined);
  const props = createProps();
  render(
    <MenuWrapper
      onClick={jest.fn()}
      selectable={false}
      data-test="main-menu"
      forceSubMenuRender
      shareProps={props}
    />,
    { useRedux: true },
  );

  await waitFor(() => {
    expect(spy).toHaveBeenCalledTimes(0);
    expect(props.addSuccessToast).toHaveBeenCalledTimes(0);
    expect(props.addDangerToast).toHaveBeenCalledTimes(0);
  });

  // forceSubMenuRender keeps the menu item in the DOM for querying even
  // though the submenu popup is visually closed (pointer-events: none), so
  // bypass user-event's pointer events check to click it directly.
  await userEvent.click(screen.getByText('Copy dashboard URL'), {
    pointerEventsCheck: 0,
  });

  await waitFor(async () => {
    expect(spy).toHaveBeenCalledTimes(1);
    const value = await spy.mock.calls[0][0]();
    expect(value).toBe('http://localhost/superset/dashboard/p/123/');
    expect(props.addSuccessToast).toHaveBeenCalledTimes(0);
    expect(props.addDangerToast).toHaveBeenCalledTimes(1);
    expect(props.addDangerToast).toHaveBeenCalledWith(
      'Sorry, something went wrong. Try again later.',
    );
  });
});

test('Click on "Share dashboard by email" and succeed', async () => {
  const props = createProps();
  render(
    <MenuWrapper
      onClick={jest.fn()}
      selectable={false}
      data-test="main-menu"
      forceSubMenuRender
      shareProps={props}
    />,
    { useRedux: true },
  );

  await waitFor(() => {
    expect(props.addDangerToast).toHaveBeenCalledTimes(0);
    expect(window.location.href).toBe('');
  });

  // forceSubMenuRender keeps the menu item in the DOM for querying even
  // though the submenu popup is visually closed (pointer-events: none), so
  // bypass user-event's pointer events check to click it directly.
  await userEvent.click(screen.getByText('Share dashboard by email'), {
    pointerEventsCheck: 0,
  });

  await waitFor(() => {
    expect(props.addDangerToast).toHaveBeenCalledTimes(0);
    expect(window.location.href).toBe(
      'mailto:?Subject=Superset%20dashboard%20COVID%20Vaccine%20Dashboard%20&Body=Check%20out%20this%20dashboard%3A%20http%3A%2F%2Flocalhost%2Fsuperset%2Fdashboard%2Fp%2F123%2F',
    );
  });
});

test('Click on "Share dashboard by email" and fail', async () => {
  fetchMock.removeRoute(postDashboardPermalinkMockUrl);
  fetchMock.post(postDashboardPermalinkMockUrl, { status: 404 });
  const props = createProps();
  render(
    <MenuWrapper
      onClick={jest.fn()}
      selectable={false}
      data-test="main-menu"
      forceSubMenuRender
      shareProps={props}
    />,
    { useRedux: true },
  );

  await waitFor(() => {
    expect(props.addDangerToast).toHaveBeenCalledTimes(0);
    expect(window.location.href).toBe('');
  });

  // forceSubMenuRender keeps the menu item in the DOM for querying even
  // though the submenu popup is visually closed (pointer-events: none), so
  // bypass user-event's pointer events check to click it directly.
  await userEvent.click(screen.getByText('Share dashboard by email'), {
    pointerEventsCheck: 0,
  });

  await waitFor(() => {
    expect(window.location.href).toBe('');
    expect(props.addDangerToast).toHaveBeenCalledTimes(1);
    expect(props.addDangerToast).toHaveBeenCalledWith(
      'Sorry, something went wrong. Try again later.',
    );
  });
});

test('Should show "Embed code" menu item when feature flag is enabled and chart has data', () => {
  window.featureFlags = {
    EMBEDDABLE_CHARTS: true,
  };
  const props = createProps();
  const propsWithFormData = {
    ...props,
    latestQueryFormData: {
      datasource: '1__table',
      viz_type: 'table',
    },
  };
  render(
    <MenuWrapper
      onClick={jest.fn()}
      selectable={false}
      data-test="main-menu"
      forceSubMenuRender
      shareProps={propsWithFormData}
    />,
    { useRedux: true },
  );
  expect(screen.getByText('Embed code')).toBeInTheDocument();
});

test('Should NOT show "Embed code" when feature flag is disabled', () => {
  window.featureFlags = {
    EMBEDDABLE_CHARTS: false,
  };
  const props = createProps();
  const propsWithFormData = {
    ...props,
    latestQueryFormData: {
      datasource: '1__table',
      viz_type: 'table',
    },
  };
  render(
    <MenuWrapper
      onClick={jest.fn()}
      selectable={false}
      data-test="main-menu"
      forceSubMenuRender
      shareProps={propsWithFormData}
    />,
    { useRedux: true },
  );
  expect(screen.queryByText('Embed code')).not.toBeInTheDocument();
});

test('Should NOT show "Embed code" when chart has no data', () => {
  window.featureFlags = {
    EMBEDDABLE_CHARTS: true,
  };
  const props = createProps();
  render(
    <MenuWrapper
      onClick={jest.fn()}
      selectable={false}
      data-test="main-menu"
      forceSubMenuRender
      shareProps={props}
    />,
    { useRedux: true },
  );
  expect(screen.queryByText('Embed code')).not.toBeInTheDocument();
});

test('Should NOT show "Embed code" when latestQueryFormData is empty object', () => {
  window.featureFlags = {
    EMBEDDABLE_CHARTS: true,
  };
  const props = createProps();
  const propsWithEmptyFormData = {
    ...props,
    latestQueryFormData: {},
  };
  render(
    <MenuWrapper
      onClick={jest.fn()}
      selectable={false}
      data-test="main-menu"
      forceSubMenuRender
      shareProps={propsWithEmptyFormData}
    />,
    { useRedux: true },
  );
  expect(screen.queryByText('Embed code')).not.toBeInTheDocument();
});

test('Should render "Embed code" with data-test attribute', () => {
  window.featureFlags = {
    EMBEDDABLE_CHARTS: true,
  };
  const props = createProps();
  const propsWithFormData = {
    ...props,
    latestQueryFormData: {
      datasource: '1__table',
      viz_type: 'table',
    },
  };
  render(
    <MenuWrapper
      onClick={jest.fn()}
      selectable={false}
      data-test="main-menu"
      forceSubMenuRender
      shareProps={propsWithFormData}
    />,
    { useRedux: true },
  );
  expect(screen.getByTestId('embed-code-button')).toBeInTheDocument();
});

const tabsInitialState = {
  dashboardInfo: { id: 26, slug: 'sales' },
  dashboardState: { activeTabs: ['TAB-regions', 'TAB-emea'] },
  dashboardLayout: {
    past: [],
    future: [],
    present: {
      ROOT_ID: { type: 'ROOT', children: ['TABS-top'] },
      'TABS-top': { type: 'TABS', children: ['TAB-regions'] },
      'TAB-regions': {
        type: 'TAB',
        children: ['TABS-nested'],
        meta: { text: 'Regions' },
      },
      'TABS-nested': { type: 'TABS', children: ['TAB-emea'] },
      'TAB-emea': { type: 'TAB', children: [], meta: { text: 'EMEA' } },
    },
  },
};

test('copies a readable link to the active tab and names it in the toast', async () => {
  spy.mockResolvedValue(undefined);
  const props = {
    ...createProps(),
    tabLinkMenuItemTitle: 'Copy link to this tab',
  };
  render(
    <MenuWrapper
      onClick={jest.fn()}
      selectable={false}
      forceSubMenuRender
      shareProps={props}
    />,
    { useRedux: true, initialState: tabsInitialState },
  );

  await userEvent.click(screen.getByText('Copy link to this tab'), {
    pointerEventsCheck: 0,
  });

  await waitFor(async () => {
    expect(spy).toHaveBeenCalledTimes(1);
    expect(await spy.mock.calls[0][0]()).toBe(
      'http://localhost/dashboard/sales/?active_tabs=regions/emea',
    );
    expect(props.addSuccessToast).toHaveBeenCalledWith(
      'Copied link to the "EMEA" tab',
    );
  });
  expect(
    fetchMock.callHistory.calls(postDashboardPermalinkMockUrl),
  ).toHaveLength(0);
});

test('offers no tab link on a dashboard without tabs', () => {
  render(
    <MenuWrapper
      onClick={jest.fn()}
      selectable={false}
      forceSubMenuRender
      shareProps={{
        ...createProps(),
        tabLinkMenuItemTitle: 'Copy link to this tab',
      }}
    />,
    { useRedux: true },
  );

  expect(screen.queryByText('Copy link to this tab')).not.toBeInTheDocument();
  expect(screen.getByText('Copy dashboard URL')).toBeInTheDocument();
});

const renderWithShareProps = (shareProps: ShareMenuItemProps) =>
  render(
    <MenuWrapper
      onClick={jest.fn()}
      selectable={false}
      data-test="main-menu"
      forceSubMenuRender
      shareProps={shareProps}
    />,
    { useRedux: true },
  );

const chartFormData = { datasource: '1__table', viz_type: 'table' };

test('Should render only the items the caller allows', () => {
  window.featureFlags = { EMBEDDABLE_CHARTS: true };
  renderWithShareProps({
    ...createProps(),
    latestQueryFormData: chartFormData,
    canCopyLink: false,
    canShareByEmail: true,
    canEmbedCode: false,
  });

  expect(screen.queryByText('Copy dashboard URL')).not.toBeInTheDocument();
  expect(screen.getByText('Share dashboard by email')).toBeInTheDocument();
  expect(screen.queryByText('Embed code')).not.toBeInTheDocument();
});

test('Should keep "Embed code" behind EMBEDDABLE_CHARTS when allowed', () => {
  renderWithShareProps({
    ...createProps(),
    latestQueryFormData: chartFormData,
    canCopyLink: false,
    canShareByEmail: false,
    canEmbedCode: true,
  });

  expect(screen.queryByText('Test Dashboard')).not.toBeInTheDocument();
  expect(screen.queryByText('Embed code')).not.toBeInTheDocument();
});

test('Should render no submenu when the caller allows no items', () => {
  window.featureFlags = { EMBEDDABLE_CHARTS: true };
  renderWithShareProps({
    ...createProps(),
    latestQueryFormData: chartFormData,
    canCopyLink: false,
    canShareByEmail: false,
    canEmbedCode: false,
  });

  expect(screen.queryByText('Test Dashboard')).not.toBeInTheDocument();
});
