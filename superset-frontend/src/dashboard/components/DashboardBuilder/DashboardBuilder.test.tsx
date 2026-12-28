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
// Imported first: loading this before 'spec/helpers/testing-library' or
// '@superset-ui/core' ensures mockAntdWithDesktopBreakpoint is defined
// before anything transitively requires (and thus mocks) 'antd'.
import { mockAntdWithDesktopBreakpoint } from 'spec/helpers/mobileTestUtils';
import fetchMock from 'fetch-mock';
import {
  act,
  fireEvent,
  render,
  within,
  screen,
  waitFor,
} from 'spec/helpers/testing-library';
import { addAlpha, FeatureFlag } from '@superset-ui/core';
import { supersetTheme } from '@apache-superset/core/theme';
import {
  OPEN_FILTER_BAR_WIDTH,
  CLOSED_FILTER_BAR_WIDTH,
} from 'src/dashboard/constants';
import DashboardBuilder from 'src/dashboard/components/DashboardBuilder/DashboardBuilder';
import { useIsMobile } from 'src/hooks/useIsMobile';
import useStoredSidebarWidth from 'src/components/ResizableSidebar/useStoredSidebarWidth';
import {
  onRefresh,
  fetchFaveStar,
  setActiveTab,
  setEditMode,
  setDirectPathToChild,
} from 'src/dashboard/actions/dashboardState';
import {
  dashboardLayout as undoableDashboardLayout,
  dashboardLayoutWithTabs as undoableDashboardLayoutWithTabs,
} from 'spec/fixtures/mockDashboardLayout';
import { storeWithState } from 'spec/fixtures/mockStore';
import mockState from 'spec/fixtures/mockState';
import {
  DASHBOARD_GRID_ID,
  DASHBOARD_ROOT_ID,
} from 'src/dashboard/util/constants';
import {
  DASHBOARD_GRID_TYPE,
  DASHBOARD_ROOT_TYPE,
} from 'src/dashboard/util/componentTypes';
import { isEmbedded } from 'src/dashboard/util/isEmbedded';
import { FilterBarOrientation } from 'src/dashboard/types';
import DashboardVersionHistory from 'src/features/versionHistory/DashboardVersionHistory';
import { hydrateDashboard } from 'src/dashboard/actions/hydrate';
import {
  fetchDashboardHydrationData,
  type DashboardHydrationData,
} from 'src/features/versionHistory/api';
import { useDashboardVersionPreview } from 'src/features/versionHistory/useDashboardVersionPreview';
import {
  openVersionHistoryPanel,
  versionRestored,
} from 'src/features/versionHistory/reducer';
import { UiConfigContext } from 'src/components/UiConfigContext';
import * as useNativeFiltersModule from './state';
import * as UiConfigContextModule from 'src/components/UiConfigContext';

fetchMock.get('glob:*/csstemplateasyncmodelview/api/read', {});
fetchMock.put('glob:*/api/v1/dashboard/*', {});
// Add mock for logging endpoint
fetchMock.post('glob:*/log/?*', {});

// Mock useBreakpoint to return desktop breakpoints (prevents mobile rendering)
jest.mock('antd', () => mockAntdWithDesktopBreakpoint());

jest.mock('src/dashboard/actions/dashboardState', () => ({
  ...jest.requireActual('src/dashboard/actions/dashboardState'),
  onRefresh: jest.fn(() => ({ type: 'mock-refresh' })),
  fetchFaveStar: jest.fn(),
  setActiveTab: jest.fn(),
  setDirectPathToChild: jest.fn(),
}));
jest.mock('src/components/ResizableSidebar/useStoredSidebarWidth');

// mock following dependent components to fix the prop warnings
jest.mock('@superset-ui/core/components/Select/Select', () => {
  const MockSelect = () => <div data-test="mock-select" />;
  MockSelect.displayName = 'MockSelect';
  return MockSelect;
});
jest.mock('@superset-ui/core/components/Select/AsyncSelect', () => {
  const MockAsyncSelect = () => <div data-test="mock-async-select" />;
  MockAsyncSelect.displayName = 'MockAsyncSelect';
  return MockAsyncSelect;
});
jest.mock('@superset-ui/core/components/PageHeaderWithActions', () => {
  const MockPageHeaderWithActions = () => (
    <div data-test="mock-page-header-with-actions" />
  );
  MockPageHeaderWithActions.displayName = 'MockPageHeaderWithActions';
  return {
    PageHeaderWithActions: MockPageHeaderWithActions,
  };
});
jest.mock(
  'src/dashboard/components/nativeFilters/FiltersConfigModal/FiltersConfigModal',
  () => {
    const MockFiltersConfigModal = () => (
      <div data-test="mock-filters-config-modal" />
    );
    MockFiltersConfigModal.displayName = 'MockFiltersConfigModal';
    return MockFiltersConfigModal;
  },
);
jest.mock('src/dashboard/components/BuilderComponentPane', () => {
  const MockBuilderComponentPane = () => (
    <div data-test="mock-builder-component-pane" />
  );
  MockBuilderComponentPane.displayName = 'MockBuilderComponentPane';
  return MockBuilderComponentPane;
});
jest.mock('src/dashboard/components/nativeFilters/FilterBar', () => {
  const MockFilterBar = () => <div data-test="mock-filter-bar" />;
  MockFilterBar.displayName = 'MockFilterBar';
  return MockFilterBar;
});
// Exposes the sticky offset the builder hands to tab bars in the grid.
jest.mock('src/dashboard/containers/DashboardGrid', () => {
  const { useContext } = jest.requireActual('react');
  const { StickyTabsOffsetContext } = jest.requireActual(
    'src/dashboard/components/gridComponents/TabsRenderer/StickyTabsOffsetContext',
  );
  const MockDashboardGrid = () => {
    const stickyTabsOffset = useContext(StickyTabsOffsetContext);
    return (
      <div
        data-test="mock-dashboard-grid"
        data-sticky-tabs-offset={stickyTabsOffset ?? 'none'}
      />
    );
  };
  MockDashboardGrid.displayName = 'MockDashboardGrid';
  return MockDashboardGrid;
});
// The real component renders null, so mock it with a visible marker to let
// tests assert whether DashboardBuilder mounts it.
jest.mock('src/features/versionHistory/DashboardVersionHistory', () => ({
  __esModule: true,
  // Renders a marker inside the column so placement can be asserted; the
  // real component's restore modal portals out, which is irrelevant here.
  default: jest.fn(() => <aside data-test="mock-dashboard-version-history" />),
}));
jest.mock('src/features/versionHistory/VersionHistoryPanel', () => ({
  __esModule: true,
  default: () => <aside data-test="mock-history-panel" />,
}));
jest.mock('src/features/versionHistory/useDashboardVersionPreview', () => ({
  useDashboardVersionPreview: jest.fn(),
}));
jest.mock('src/features/versionHistory/useVersionActions', () => ({
  useVersionActions: () => ({
    requestRestore: jest.fn(),
    openAsNew: jest.fn(),
    restoreModal: null,
  }),
}));
jest.mock('src/features/versionHistory/useVersionActivity', () => ({
  useVersionActivity: () => ({
    records: [],
    timeline: [],
    newestGroup: null,
    currentVersionStatus: 'empty',
    isListCurrent: true,
    count: 0,
    isLoading: false,
    error: null,
    hasMore: false,
    truncated: false,
    loadMore: jest.fn(),
    refresh: jest.fn(),
  }),
}));
jest.mock('src/features/versionHistory/api', () => ({
  ...jest.requireActual('src/features/versionHistory/api'),
  fetchDashboardHydrationData: jest.fn(),
}));
jest.mock('src/dashboard/actions/hydrate', () => ({
  ...jest.requireActual('src/dashboard/actions/hydrate'),
  hydrateDashboard: jest.fn(() => ({ type: 'TEST_HYDRATE_DASHBOARD' })),
}));

jest.mock('src/dashboard/components/Header/HeadlessAutoRefresh', () => {
  const RealHeadless = jest.requireActual(
    'src/dashboard/components/Header/HeadlessAutoRefresh',
  ).default;
  const MockHeadlessAutoRefresh = () => (
    <div data-test="mock-headless-auto-refresh">
      <RealHeadless />
    </div>
  );
  MockHeadlessAutoRefresh.displayName = 'MockHeadlessAutoRefresh';
  return MockHeadlessAutoRefresh;
});
jest.mock('src/hooks/useIsMobile', () => ({
  ...jest.requireActual('src/hooks/useIsMobile'),
  useIsMobile: jest.fn().mockReturnValue(false),
}));
jest.mock('src/dashboard/util/isEmbedded', () => ({
  isEmbedded: jest.fn(() => false),
}));

let favStarStub: jest.Mock;
let activeTabsStub: jest.Mock;

function installDashboardBuilderStubs() {
  // Invoked on mount, so stub it instead of making a request.
  favStarStub = (fetchFaveStar as jest.Mock).mockReturnValue({
    type: 'mock-action',
  });
  activeTabsStub = (setActiveTab as jest.Mock).mockReturnValue({
    type: 'mock-action',
  });
  (useStoredSidebarWidth as jest.Mock).mockImplementation(() => [
    100,
    jest.fn(),
  ]);
  return () => {
    favStarStub.mockReset();
    activeTabsStub.mockReset();
    (useStoredSidebarWidth as jest.Mock).mockReset();
  };
}

function setup(overrideState = {}) {
  return render(<DashboardBuilder />, {
    useRedux: true,
    store: storeWithState({
      ...mockState,
      dashboardLayout: undoableDashboardLayout,
      ...overrideState,
    }),
    useDnd: true,
    useRouter: true,
    useTheme: true,
  });
}

test('should render a StickyContainer with class "dashboard"', () => {
  const restoreDashboardStubs = installDashboardBuilderStubs();
  try {
    const { getByTestId } = setup();
    const stickyContainer = getByTestId('dashboard-content-wrapper');
    expect(stickyContainer).toHaveClass('dashboard');
  } finally {
    restoreDashboardStubs();
  }
});

// jsdom lays nothing out; report a height for the sticky header so the
// offset handed to the grid is distinguishable from "no offset".
function mockHeaderHeight(height: number) {
  return jest
    .spyOn(HTMLElement.prototype, 'getBoundingClientRect')
    .mockImplementation(function measure(this: HTMLElement) {
      const size =
        this.dataset.test === 'dashboard-header-wrapper' ? height : 0;
      return {
        x: 0,
        y: 0,
        top: 0,
        left: 0,
        right: 0,
        bottom: size,
        width: 0,
        height: size,
        toJSON: () => ({}),
      } as DOMRect;
    });
}

test('hands the sticky header height to tab bars in the grid while viewing', async () => {
  const restoreDashboardStubs = installDashboardBuilderStubs();
  try {
    const rectSpy = mockHeaderHeight(120);
    try {
      const { findByTestId } = setup();
      expect(await findByTestId('mock-dashboard-grid')).toHaveAttribute(
        'data-sticky-tabs-offset',
        '120',
      );
    } finally {
      rectSpy.mockRestore();
    }
  } finally {
    restoreDashboardStubs();
  }
});

test('mounts the version-history panel inside the dashboard content area, below the header, on every breakpoint', async () => {
  const restoreDashboardStubs = installDashboardBuilderStubs();
  try {
    // An earlier overflow fix had turned the panel into a
    // fixed, full-viewport overlay (z 101) that covered the global nav and
    // the dashboard's Share / Edit / ⋯ controls. It must instead live in the
    // content area like the chart panel in Explore.
    window.featureFlags = { [FeatureFlag.VersionHistory]: true };
    const rectSpy = mockHeaderHeight(120);
    try {
      const { findByTestId, getByTestId, container } = setup();
      const column = await findByTestId('dashboard-version-history-column');
      expect(
        await findByTestId('mock-dashboard-version-history'),
      ).toBeInTheDocument();

      // In the dashboard's own grid, not portaled to the body.
      expect(container.contains(column)).toBe(true);
      expect(column.parentElement).not.toBe(document.body);
      // The header and its controls precede the panel in the document flow.
      const header = getByTestId('dashboard-header-wrapper');
      expect(
        header.compareDocumentPosition(column) &
          Node.DOCUMENT_POSITION_FOLLOWING,
      ).toBeTruthy();

      // One layout at every viewport width: the panel is anchored
      // absolutely inside the CONTENT cell (column 2, row 2), so it adds no
      // width to the page and leaves nothing beside the header. It stacks
      // below the sticky header (99) so the header stays clickable.
      expect(column).toHaveStyleRule('position', 'absolute');
      expect(column).toHaveStyleRule('grid-column', '2');
      expect(column).toHaveStyleRule('grid-row', '2');
      expect(column).toHaveStyleRule('right', '0');
      expect(column).toHaveStyleRule('align-self', 'stretch');
      expect(column).toHaveStyleRule('z-index', '98');
      expect(column).toHaveStyleRule('display', 'none', { target: ':empty' });
      // No breakpoint switches the layout.
      const narrow = { media: `(max-width: ${supersetTheme.screenXLMax}px)` };
      expect(column).not.toHaveStyleRule('position', 'absolute', narrow);
      // The panel itself sticks below the measured header height while the
      // page scrolls, so it never slides under the header.
      expect(column).toHaveStyleRule('top', '120px', { target: 'aside' });
      expect(column).toHaveStyleRule('height', 'calc(100vh - 120px)', {
        target: 'aside',
      });
    } finally {
      rectSpy.mockRestore();
      window.featureFlags = {};
    }
  } finally {
    restoreDashboardStubs();
  }
});

test('resizes history below the visible header as the navigation scrolls away', async () => {
  const restoreDashboardStubs = installDashboardBuilderStubs();
  try {
    window.featureFlags = { [FeatureFlag.VersionHistory]: true };
    const addListenerSpy = jest.spyOn(window, 'addEventListener');
    const removeListenerSpy = jest.spyOn(window, 'removeEventListener');
    let headerTop = 64;
    const rectSpy = jest
      .spyOn(HTMLElement.prototype, 'getBoundingClientRect')
      .mockImplementation(function measure(this: HTMLElement) {
        return this.dataset.test === 'dashboard-header-wrapper'
          ? new DOMRect(0, headerTop, 1000, 120)
          : new DOMRect();
      });
    try {
      const { findByTestId, unmount } = setup();
      const column = await findByTestId('dashboard-version-history-column');
      const aside = { target: 'aside' };
      expect(column).toHaveStyleRule('height', 'calc(100vh - 184px)', aside);
      headerTop = 0;
      fireEvent.scroll(column);
      expect(column).toHaveStyleRule('height', 'calc(100vh - 120px)', aside);
      headerTop = -200;
      fireEvent.scroll(column);
      expect(column).toHaveStyleRule('height', 'calc(100vh - 120px)', aside);
      headerTop = 64;
      fireEvent.scroll(window);
      expect(column).toHaveStyleRule('height', 'calc(100vh - 184px)', aside);
      const scrollListener = addListenerSpy.mock.calls.find(
        ([type, , options]) =>
          type === 'scroll' &&
          typeof options === 'object' &&
          options.capture &&
          options.passive,
      )?.[1];
      expect(scrollListener).toBeDefined();
      unmount();
      expect(removeListenerSpy).toHaveBeenCalledWith(
        'scroll',
        scrollListener,
        true,
      );
      expect(removeListenerSpy).toHaveBeenCalledWith('resize', scrollListener);
    } finally {
      rectSpy.mockRestore();
      addListenerSpy.mockRestore();
      removeListenerSpy.mockRestore();
      window.featureFlags = {};
    }
  } finally {
    restoreDashboardStubs();
  }
});

test('does not measure history on scroll when its flag is off', async () => {
  const restoreDashboardStubs = installDashboardBuilderStubs();
  try {
    window.featureFlags = { [FeatureFlag.VersionHistory]: false };
    const rectSpy = jest.spyOn(HTMLElement.prototype, 'getBoundingClientRect');
    try {
      const { findByTestId, unmount } = setup();
      await findByTestId('dashboard-header-wrapper');
      rectSpy.mockClear();
      fireEvent.scroll(window);
      expect(rectSpy).not.toHaveBeenCalled();
      unmount();
    } finally {
      rectSpy.mockRestore();
      window.featureFlags = {};
    }
  } finally {
    restoreDashboardStubs();
  }
});

test('leaves tab bars in the grid unpinned in report mode (?standalone=3)', async () => {
  const restoreDashboardStubs = installDashboardBuilderStubs();
  try {
    // Report screenshots of large dashboards are captured tile by tile while
    // scrolling the page; a pinned bar would repeat in every tile.
    const originalHref = window.location.href;
    window.history.replaceState({}, '', '/?standalone=3');
    const rectSpy = mockHeaderHeight(120);
    try {
      const { findByTestId } = setup();
      expect(await findByTestId('mock-dashboard-grid')).toHaveAttribute(
        'data-sticky-tabs-offset',
        'none',
      );
    } finally {
      rectSpy.mockRestore();
      window.history.replaceState({}, '', originalHref);
    }
  } finally {
    restoreDashboardStubs();
  }
});

test('leaves tab bars in the grid unpinned while a chart is maximized', async () => {
  const restoreDashboardStubs = installDashboardBuilderStubs();
  try {
    const rectSpy = mockHeaderHeight(120);
    try {
      const { findByTestId } = setup({
        dashboardState: { ...mockState.dashboardState, fullSizeChartId: 123 },
      });
      expect(await findByTestId('mock-dashboard-grid')).toHaveAttribute(
        'data-sticky-tabs-offset',
        'none',
      );
    } finally {
      rectSpy.mockRestore();
    }
  } finally {
    restoreDashboardStubs();
  }
});

test('leaves tab bars in the grid unpinned in the mobile viewport', async () => {
  const restoreDashboardStubs = installDashboardBuilderStubs();
  try {
    (useIsMobile as jest.Mock).mockReturnValue(true);
    const rectSpy = mockHeaderHeight(120);
    try {
      const { findByTestId } = setup();
      expect(await findByTestId('mock-dashboard-grid')).toHaveAttribute(
        'data-sticky-tabs-offset',
        'none',
      );
    } finally {
      rectSpy.mockRestore();
      (useIsMobile as jest.Mock).mockReturnValue(false);
    }
  } finally {
    restoreDashboardStubs();
  }
});

test('should add the "dashboard--editing" class if editMode=true', () => {
  const restoreDashboardStubs = installDashboardBuilderStubs();
  try {
    const { getByTestId } = setup({
      dashboardState: { ...mockState.dashboardState, editMode: true },
    });
    const stickyContainer = getByTestId('dashboard-content-wrapper');
    expect(stickyContainer).toHaveClass('dashboard dashboard--editing');
  } finally {
    restoreDashboardStubs();
  }
});

test('should render a DragDroppable DashboardHeader', () => {
  const restoreDashboardStubs = installDashboardBuilderStubs();
  try {
    const { queryByTestId } = setup();
    const header = queryByTestId('dashboard-header-container');
    expect(header).toBeInTheDocument();
  } finally {
    restoreDashboardStubs();
  }
});

test('should hide DashboardHeader when standalone mode hides nav and title (?standalone=2)', () => {
  const restoreDashboardStubs = installDashboardBuilderStubs();
  try {
    // React-level equivalent of the legacy `cy.get('#app-menu').should('not.exist')`
    // Cypress assertion. The `#app-menu` node lives in Flask's spa.html template,
    // gated by `{% if standalone_mode %}`, so RTL cannot reach it directly.
    // `?standalone=2` maps to DashboardStandaloneMode.HideNavAndTitle, which the
    // DashboardBuilder honours by suppressing the React-side DashboardHeader.
    const originalHref = window.location.href;
    window.history.replaceState({}, '', '/?standalone=2');
    try {
      const { queryByTestId } = setup();
      expect(
        queryByTestId('dashboard-header-container'),
      ).not.toBeInTheDocument();
    } finally {
      window.history.replaceState({}, '', originalHref);
    }
  } finally {
    restoreDashboardStubs();
  }
});

test('should mount HeadlessAutoRefresh when the header is hidden (?standalone=2)', () => {
  const restoreDashboardStubs = installDashboardBuilderStubs();
  try {
    // Regression test for #25970: the auto-refresh timer lives in the header,
    // so hiding the header must swap in the headless driver — reverting the
    // conditional in DashboardBuilder would strand standalone dashboards with
    // no refresh timer at all.
    const originalHref = window.location.href;
    window.history.replaceState({}, '', '/?standalone=2');
    try {
      const { queryByTestId } = setup();
      expect(queryByTestId('mock-headless-auto-refresh')).toBeInTheDocument();
      expect(
        queryByTestId('dashboard-header-container'),
      ).not.toBeInTheDocument();
    } finally {
      window.history.replaceState({}, '', originalHref);
    }
  } finally {
    restoreDashboardStubs();
  }
});

test('should not mount HeadlessAutoRefresh when the header is visible', () => {
  const restoreDashboardStubs = installDashboardBuilderStubs();
  try {
    const { queryByTestId } = setup();
    expect(queryByTestId('dashboard-header-container')).toBeInTheDocument();
    expect(queryByTestId('mock-headless-auto-refresh')).not.toBeInTheDocument();
  } finally {
    restoreDashboardStubs();
  }
});

test('should not start any auto-refresh in report mode (?standalone=3)', () => {
  const restoreDashboardStubs = installDashboardBuilderStubs();
  try {
    // Report mode drives one-shot screenshot renders (email reports,
    // thumbnails); a live refresh timer there could re-fetch charts
    // mid-capture, so neither the header nor the headless driver may mount.
    const originalHref = window.location.href;
    window.history.replaceState({}, '', '/?standalone=3');
    try {
      const { queryByTestId } = setup();
      expect(
        queryByTestId('dashboard-header-container'),
      ).not.toBeInTheDocument();
      expect(
        queryByTestId('mock-headless-auto-refresh'),
      ).not.toBeInTheDocument();
    } finally {
      window.history.replaceState({}, '', originalHref);
    }
  } finally {
    restoreDashboardStubs();
  }
});

test('should keep the DashboardHeader when standalone mode only hides nav (?standalone=1)', () => {
  const restoreDashboardStubs = installDashboardBuilderStubs();
  try {
    // `?standalone=1` maps to DashboardStandaloneMode.HideNav, which only hides the
    // Flask-rendered global app menu (#app-menu) — it must NOT suppress the React-side
    // DashboardHeader. This pins the boundary against HideNavAndTitle (?standalone=2).
    const originalHref = window.location.href;
    window.history.replaceState({}, '', '/?standalone=1');
    try {
      const { queryByTestId } = setup();
      expect(queryByTestId('dashboard-header-container')).toBeInTheDocument();
    } finally {
      window.history.replaceState({}, '', originalHref);
    }
  } finally {
    restoreDashboardStubs();
  }
});

test('should keep the header hidden in standalone mode (?standalone=2) while editMode is active', () => {
  const restoreDashboardStubs = installDashboardBuilderStubs();
  try {
    // Orthogonality analogue of the legacy `?edit=true&standalone=true` Cypress mount.
    // editMode is sourced from Redux (state.dashboardState.editMode), not the URL —
    // DashboardBuilder only reads URL_PARAMS.standalone — so the legacy `edit=true`
    // param is inert here and is intentionally omitted. Contract under test:
    // standalone=2 (HideNavAndTitle) suppresses DashboardHeader even while editMode
    // drives the `dashboard--editing` class on the wrapper.
    const originalHref = window.location.href;
    window.history.replaceState({}, '', '/?standalone=2');
    try {
      const { getByTestId, queryByTestId } = setup({
        dashboardState: { ...mockState.dashboardState, editMode: true },
      });
      expect(getByTestId('dashboard-content-wrapper')).toHaveClass(
        'dashboard dashboard--editing',
      );
      expect(
        queryByTestId('dashboard-header-container'),
      ).not.toBeInTheDocument();
    } finally {
      window.history.replaceState({}, '', originalHref);
    }
  } finally {
    restoreDashboardStubs();
  }
});

test('should render a Sticky top-level Tabs if the dashboard has tabs', async () => {
  const restoreDashboardStubs = installDashboardBuilderStubs();
  try {
    const { findAllByTestId } = setup({
      dashboardLayout: undoableDashboardLayoutWithTabs,
    });
    const sticky = await findAllByTestId('nav-list');

    expect(sticky.length).toBe(1);
    expect(sticky[0]).toHaveAttribute('id', 'TABS_ID');

    const dashboardTabComponents = within(sticky[0]).getAllByRole('tab');
    const tabChildren =
      undoableDashboardLayoutWithTabs.present.TABS_ID.children;
    expect(dashboardTabComponents.length).toBe(tabChildren.length);
    tabChildren.forEach((tabId, i) => {
      const idMatcher = new RegExp(`${tabId}$`);
      expect(dashboardTabComponents[i]).toHaveAttribute(
        'id',
        expect.stringMatching(idMatcher),
      );
    });
  } finally {
    restoreDashboardStubs();
  }
});

test('should render one Tabs and two TabPane', async () => {
  const restoreDashboardStubs = installDashboardBuilderStubs();
  try {
    const { findAllByRole } = setup({
      dashboardLayout: undoableDashboardLayoutWithTabs,
    });
    const tabs = await findAllByRole('tablist');
    expect(tabs.length).toBe(1);
    const tabPanels = await findAllByRole('tabpanel');
    expect(tabPanels.length).toBe(2);
  } finally {
    restoreDashboardStubs();
  }
});

test('should render a TabPane and DashboardGrid for first Tab', async () => {
  const restoreDashboardStubs = installDashboardBuilderStubs();
  try {
    const { findByTestId } = setup({
      dashboardLayout: undoableDashboardLayoutWithTabs,
    });
    const parentSize = await findByTestId('grid-container');
    const firstTab = screen.getByText('tab1');
    expect(firstTab).toBeInTheDocument();
    const tabPanels = within(parentSize).getAllByRole('tabpanel', {
      // to include invisible tab panels
      hidden: false,
    });
    expect(
      within(tabPanels[0]).getAllByTestId('mock-dashboard-grid').length,
    ).toBe(1);
  } finally {
    restoreDashboardStubs();
  }
});

test('should render a TabPane and DashboardGrid for second Tab', async () => {
  const restoreDashboardStubs = installDashboardBuilderStubs();
  try {
    const { findByTestId } = setup({
      dashboardLayout: undoableDashboardLayoutWithTabs,
      dashboardState: {
        ...mockState.dashboardState,
        directPathToChild: [DASHBOARD_ROOT_ID, 'TABS_ID', 'TAB_ID2'],
      },
    });
    const parentSize = await findByTestId('grid-container');
    const secondTab = screen.getByText('tab2');
    expect(secondTab).toBeInTheDocument();
    fireEvent.click(secondTab);
    const tabPanels = within(parentSize).getAllByRole('tabpanel', {
      // to include invisible tab panels
      hidden: true,
    });
    expect(
      within(tabPanels[0]).getAllByTestId('mock-dashboard-grid').length,
    ).toBe(1);
  } finally {
    restoreDashboardStubs();
  }
});

test('should render a BuilderComponentPane if editMode=false and user selects "Insert Components" pane', () => {
  const restoreDashboardStubs = installDashboardBuilderStubs();
  try {
    const { queryAllByTestId } = setup();
    const builderComponents = queryAllByTestId('mock-builder-component-pane');
    expect(builderComponents.length).toBe(0);
  } finally {
    restoreDashboardStubs();
  }
});

test('should render a BuilderComponentPane if editMode=true and user selects "Insert Components" pane', () => {
  const restoreDashboardStubs = installDashboardBuilderStubs();
  try {
    const { queryAllByTestId } = setup({
      dashboardState: { ...mockState.dashboardState, editMode: true },
    });
    const builderComponents = queryAllByTestId('mock-builder-component-pane');
    expect(builderComponents.length).toBeGreaterThanOrEqual(1);
  } finally {
    restoreDashboardStubs();
  }
});

test('should change redux state if a top-level Tab is clicked', async () => {
  const restoreDashboardStubs = installDashboardBuilderStubs();
  try {
    (setDirectPathToChild as jest.Mock).mockImplementation(arg0 => ({
      type: 'type',
      arg0,
    }));
    const { findByRole } = setup({
      dashboardLayout: undoableDashboardLayoutWithTabs,
    });
    const tabList = await findByRole('tablist');
    const tabs = within(tabList).getAllByRole('tab');
    expect(setDirectPathToChild).toHaveBeenCalledTimes(0);
    fireEvent.click(tabs[1]);
    expect(setDirectPathToChild).toHaveBeenCalledWith([
      'ROOT_ID',
      'TABS_ID',
      'TAB_ID2',
    ]);
    (setDirectPathToChild as jest.Mock).mockReset();
  } finally {
    restoreDashboardStubs();
  }
});

test('should not display a loading spinner when saving is not in progress', () => {
  const restoreDashboardStubs = installDashboardBuilderStubs();
  try {
    const { queryByTestId } = setup();

    expect(queryByTestId('loading-indicator')).not.toBeInTheDocument();
  } finally {
    restoreDashboardStubs();
  }
});

test('should display a loading spinner when saving is in progress', async () => {
  const restoreDashboardStubs = installDashboardBuilderStubs();
  try {
    const { findByTestId } = setup({
      dashboardState: { ...mockState.dashboardState, dashboardIsSaving: true },
    });

    expect(await findByTestId('loading-indicator')).toBeVisible();
  } finally {
    restoreDashboardStubs();
  }
});

test('should set FilterBar width by useStoredSidebarWidth', () => {
  const restoreDashboardStubs = installDashboardBuilderStubs();
  try {
    const expectedValue = 200;
    const setter = jest.fn();
    (useStoredSidebarWidth as jest.Mock).mockImplementation(() => [
      expectedValue,
      setter,
    ]);
    const { getByTestId } = setup({
      dashboardInfo: {
        ...mockState.dashboardInfo,
        dash_edit_perm: true,
      },
    });
    const filterbar = getByTestId('dashboard-filters-panel');
    expect(filterbar).toHaveStyleRule('width', `${expectedValue}px`);
  } finally {
    restoreDashboardStubs();
  }
});

test('header is bounded by its grid track with an open filter bar', () => {
  const restoreDashboardStubs = installDashboardBuilderStubs();
  try {
    const expectedValue = 320;
    const setter = jest.fn();
    (useStoredSidebarWidth as jest.Mock).mockImplementation(() => [
      expectedValue,
      setter,
    ]);
    const nativeFiltersSpy = jest
      .spyOn(useNativeFiltersModule, 'useNativeFilters')
      .mockReturnValue({
        showDashboard: true,
        missingInitialFilters: [],
        dashboardFiltersOpen: true,
        toggleDashboardFiltersOpen: jest.fn(),
        nativeFiltersEnabled: true,
        hasFilters: true,
      });

    const { getByTestId } = setup();

    // Sized from the grid track, not the viewport: `100vw` includes the
    // scrollbar gutter, so capping against it pushed the header past the
    // visible edge whenever a scrollbar took up space.
    const header = getByTestId('dashboard-header-wrapper');
    expect(header).toHaveStyleRule('max-width', '100%');
    expect(header).toHaveStyleRule('min-width', '0');

    nativeFiltersSpy.mockRestore();
  } finally {
    restoreDashboardStubs();
  }
});

test('header is bounded by its grid track with a collapsed filter bar', () => {
  const restoreDashboardStubs = installDashboardBuilderStubs();
  try {
    const setter = jest.fn();
    (useStoredSidebarWidth as jest.Mock).mockImplementation(() => [
      OPEN_FILTER_BAR_WIDTH,
      setter,
    ]);
    const nativeFiltersSpy = jest
      .spyOn(useNativeFiltersModule, 'useNativeFilters')
      .mockReturnValue({
        showDashboard: true,
        missingInitialFilters: [],
        dashboardFiltersOpen: false,
        toggleDashboardFiltersOpen: jest.fn(),
        nativeFiltersEnabled: true,
        hasFilters: true,
      });

    const { getByTestId } = setup();

    const header = getByTestId('dashboard-header-wrapper');
    expect(header).toHaveStyleRule('max-width', '100%');
    expect(header).toHaveStyleRule('min-width', '0');

    nativeFiltersSpy.mockRestore();
  } finally {
    restoreDashboardStubs();
  }
});

test('header is bounded by its grid track with no filter bar', () => {
  const restoreDashboardStubs = installDashboardBuilderStubs();
  try {
    const setter = jest.fn();
    (useStoredSidebarWidth as jest.Mock).mockImplementation(() => [
      OPEN_FILTER_BAR_WIDTH,
      setter,
    ]);
    const nativeFiltersSpy = jest
      .spyOn(useNativeFiltersModule, 'useNativeFilters')
      .mockReturnValue({
        showDashboard: true,
        missingInitialFilters: [],
        dashboardFiltersOpen: true,
        toggleDashboardFiltersOpen: jest.fn(),
        nativeFiltersEnabled: false,
        hasFilters: false,
      });

    const { getByTestId } = setup();

    const header = getByTestId('dashboard-header-wrapper');
    expect(header).toHaveStyleRule('max-width', '100%');
    expect(header).toHaveStyleRule('min-width', '0');

    nativeFiltersSpy.mockRestore();
  } finally {
    restoreDashboardStubs();
  }
});

test('filter panel state when featureflag is true', () => {
  const restoreDashboardStubs = installDashboardBuilderStubs();
  try {
    window.featureFlags = {
      [FeatureFlag.FilterBarClosedByDefault]: true,
    };
    const setter = jest.fn();
    (useStoredSidebarWidth as jest.Mock).mockImplementation(() => [
      CLOSED_FILTER_BAR_WIDTH,
      setter,
    ]);
    const { getByTestId } = setup({
      dashboardInfo: {
        ...mockState.dashboardInfo,
        dash_edit_perm: true,
      },
    });

    const filterbar = getByTestId('dashboard-filters-panel');
    expect(filterbar).toHaveStyleRule('width', `${CLOSED_FILTER_BAR_WIDTH}px`);
  } finally {
    restoreDashboardStubs();
  }
});

test('filter panel state when featureflag is false', () => {
  const restoreDashboardStubs = installDashboardBuilderStubs();
  try {
    window.featureFlags = {
      [FeatureFlag.FilterBarClosedByDefault]: false,
    };
    const setter = jest.fn();
    (useStoredSidebarWidth as jest.Mock).mockImplementation(() => [
      OPEN_FILTER_BAR_WIDTH,
      setter,
    ]);
    const { getByTestId } = setup({
      dashboardInfo: {
        ...mockState.dashboardInfo,
        dash_edit_perm: true,
      },
    });

    const filterbar = getByTestId('dashboard-filters-panel');
    expect(filterbar).toHaveStyleRule('width', `${OPEN_FILTER_BAR_WIDTH}px`);
  } finally {
    restoreDashboardStubs();
  }
});

test('should not render the filter bar when nativeFiltersEnabled is false', () => {
  const restoreDashboardStubs = installDashboardBuilderStubs();
  try {
    jest.spyOn(useNativeFiltersModule, 'useNativeFilters').mockReturnValue({
      showDashboard: true,
      missingInitialFilters: [],
      dashboardFiltersOpen: true,
      toggleDashboardFiltersOpen: jest.fn(),
      nativeFiltersEnabled: false,
      hasFilters: false,
    });
    const { queryByTestId } = setup();

    expect(queryByTestId('dashboard-filters-panel')).not.toBeInTheDocument();
  } finally {
    restoreDashboardStubs();
  }
});

test('should render the filter bar when nativeFiltersEnabled is true and not in edit mode', () => {
  const restoreDashboardStubs = installDashboardBuilderStubs();
  try {
    jest.spyOn(useNativeFiltersModule, 'useNativeFilters').mockReturnValue({
      showDashboard: true,
      missingInitialFilters: [],
      dashboardFiltersOpen: true,
      toggleDashboardFiltersOpen: jest.fn(),
      nativeFiltersEnabled: true,
      hasFilters: true,
    });
    const { queryByTestId } = setup();

    expect(queryByTestId('dashboard-filters-panel')).toBeInTheDocument();
  } finally {
    restoreDashboardStubs();
  }
});

test('should not render the filter bar when in edit mode even if nativeFiltersEnabled is true', () => {
  const restoreDashboardStubs = installDashboardBuilderStubs();
  try {
    jest.spyOn(useNativeFiltersModule, 'useNativeFilters').mockReturnValue({
      showDashboard: true,
      missingInitialFilters: [],
      dashboardFiltersOpen: true,
      toggleDashboardFiltersOpen: jest.fn(),
      nativeFiltersEnabled: true,
      hasFilters: true,
    });
    const { queryByTestId } = setup({
      dashboardState: { ...mockState.dashboardState, editMode: true },
    });

    expect(queryByTestId('dashboard-filters-panel')).not.toBeInTheDocument();
  } finally {
    restoreDashboardStubs();
  }
});

test('should keep the vertical filter bar reachable on a narrow standalone view (?standalone=2) even in mobile mode', () => {
  const restoreDashboardStubs = installDashboardBuilderStubs();
  try {
    // Regression test: standalone=2 (HideNavAndTitle) suppresses
    // DashboardHeader, which is the only place the mobile filter drawer's
    // trigger lives. Without excluding standalone views from mobile mode,
    // a narrow standalone dashboard would lose the drawer trigger AND the
    // always-visible desktop sidebar, leaving native filters unreachable.
    const originalHref = window.location.href;
    window.history.replaceState({}, '', '/?standalone=2');
    (useIsMobile as jest.Mock).mockReturnValueOnce(true);
    jest.spyOn(useNativeFiltersModule, 'useNativeFilters').mockReturnValue({
      showDashboard: true,
      missingInitialFilters: [],
      dashboardFiltersOpen: true,
      toggleDashboardFiltersOpen: jest.fn(),
      nativeFiltersEnabled: true,
      hasFilters: true,
    });
    try {
      const { getByTestId } = setup();
      expect(getByTestId('dashboard-filters-panel')).not.toHaveStyleRule(
        'display',
        'none',
      );
    } finally {
      window.history.replaceState({}, '', originalHref);
    }
  } finally {
    restoreDashboardStubs();
  }
});

test('should use the mobile layout in mobile mode when the URL has no standalone param', () => {
  const restoreDashboardStubs = installDashboardBuilderStubs();
  try {
    (useIsMobile as jest.Mock).mockReturnValue(true);
    jest.spyOn(useNativeFiltersModule, 'useNativeFilters').mockReturnValue({
      showDashboard: true,
      missingInitialFilters: [],
      dashboardFiltersOpen: true,
      toggleDashboardFiltersOpen: jest.fn(),
      nativeFiltersEnabled: true,
      hasFilters: true,
    });
    try {
      const { queryByTestId } = setup();
      expect(queryByTestId('dashboard-filters-panel')).not.toBeInTheDocument();
    } finally {
      (useIsMobile as jest.Mock).mockReturnValue(false);
    }
  } finally {
    restoreDashboardStubs();
  }
});

test('should keep the desktop filter bar in a narrow embedded dashboard', () => {
  const restoreDashboardStubs = installDashboardBuilderStubs();
  try {
    (useIsMobile as jest.Mock).mockReturnValue(true);
    (isEmbedded as jest.Mock).mockReturnValue(true);
    jest.spyOn(useNativeFiltersModule, 'useNativeFilters').mockReturnValue({
      showDashboard: true,
      missingInitialFilters: [],
      dashboardFiltersOpen: true,
      toggleDashboardFiltersOpen: jest.fn(),
      nativeFiltersEnabled: true,
      hasFilters: true,
    });
    try {
      const { getByTestId } = setup();
      expect(getByTestId('dashboard-filters-panel')).not.toHaveStyleRule(
        'display',
        'none',
      );
    } finally {
      (useIsMobile as jest.Mock).mockReturnValue(false);
      (isEmbedded as jest.Mock).mockReturnValue(false);
    }
  } finally {
    restoreDashboardStubs();
  }
});

test('should keep the desktop filter bar in mobile mode when uiConfig hides the title', () => {
  const restoreDashboardStubs = installDashboardBuilderStubs();
  try {
    (useIsMobile as jest.Mock).mockReturnValue(true);
    const uiConfigSpy = jest
      .spyOn(UiConfigContextModule, 'useUiConfig')
      .mockReturnValue({
        hideTitle: true,
        hideTab: false,
        hideNav: false,
        hideChartControls: false,
        emitDataMasks: false,
        emitLoadEvents: false,
        showRowLimitWarning: false,
      });
    jest.spyOn(useNativeFiltersModule, 'useNativeFilters').mockReturnValue({
      showDashboard: true,
      missingInitialFilters: [],
      dashboardFiltersOpen: true,
      toggleDashboardFiltersOpen: jest.fn(),
      nativeFiltersEnabled: true,
      hasFilters: true,
    });
    try {
      const { getByTestId } = setup();
      expect(getByTestId('dashboard-filters-panel')).not.toHaveStyleRule(
        'display',
        'none',
      );
    } finally {
      (useIsMobile as jest.Mock).mockReturnValue(false);
      uiConfigSpy.mockRestore();
    }
  } finally {
    restoreDashboardStubs();
  }
});

test('should hide the vertical filter bar in report mode (?standalone=3)', () => {
  const restoreDashboardStubs = installDashboardBuilderStubs();
  try {
    const originalHref = window.location.href;
    window.history.replaceState({}, '', '/?standalone=3');
    jest.spyOn(useNativeFiltersModule, 'useNativeFilters').mockReturnValue({
      showDashboard: true,
      missingInitialFilters: [],
      dashboardFiltersOpen: true,
      toggleDashboardFiltersOpen: jest.fn(),
      nativeFiltersEnabled: true,
      hasFilters: true,
    });
    try {
      const { getByTestId } = setup();
      expect(getByTestId('dashboard-filters-panel')).toHaveStyleRule(
        'display',
        'none',
      );
    } finally {
      window.history.replaceState({}, '', originalHref);
    }
  } finally {
    restoreDashboardStubs();
  }
});

test('should reveal the vertical filter bar in report mode when embedded ?show_filters=true is set (issue #30630)', () => {
  const restoreDashboardStubs = installDashboardBuilderStubs();
  try {
    // Regression test for #30630: embedded dashboards use ?standalone=3 to hide
    // the title/tabs/nav, but that also forced isReport=true, which unconditionally
    // hid the filter bar even when the Embedded SDK's dashboardUiConfig.filters.visible
    // (mapped to the show_filters URL param) explicitly asked for filters to show.
    const originalHref = window.location.href;
    window.history.replaceState({}, '', '/?standalone=3&show_filters=true');
    jest.spyOn(useNativeFiltersModule, 'useNativeFilters').mockReturnValue({
      showDashboard: true,
      missingInitialFilters: [],
      dashboardFiltersOpen: true,
      toggleDashboardFiltersOpen: jest.fn(),
      nativeFiltersEnabled: true,
      hasFilters: true,
    });
    try {
      const { getByTestId } = setup();
      expect(getByTestId('dashboard-filters-panel')).not.toHaveStyleRule(
        'display',
        'none',
      );
    } finally {
      window.history.replaceState({}, '', originalHref);
    }
  } finally {
    restoreDashboardStubs();
  }
});

test('should keep the filter bar hidden in report mode when ?show_filters=false is set', () => {
  const restoreDashboardStubs = installDashboardBuilderStubs();
  try {
    const originalHref = window.location.href;
    window.history.replaceState({}, '', '/?standalone=3&show_filters=false');
    jest.spyOn(useNativeFiltersModule, 'useNativeFilters').mockReturnValue({
      showDashboard: true,
      missingInitialFilters: [],
      dashboardFiltersOpen: true,
      toggleDashboardFiltersOpen: jest.fn(),
      nativeFiltersEnabled: true,
      hasFilters: true,
    });
    try {
      const { getByTestId } = setup();
      expect(getByTestId('dashboard-filters-panel')).toHaveStyleRule(
        'display',
        'none',
      );
    } finally {
      window.history.replaceState({}, '', originalHref);
    }
  } finally {
    restoreDashboardStubs();
  }
});

test('keeps the extension sidebar column out of the layout when nothing is contributed', () => {
  const restoreDashboardStubs = installDashboardBuilderStubs();
  try {
    setup();
    const column = document.getElementById(
      'superset-dashboard-extension-sidebar',
    );
    expect(column).toBeEmptyDOMElement();
    // An empty column must take no grid track, or it narrows the chart grid
    // for every dashboard, extensions or not.
    expect(column).toHaveStyleRule('display', 'none', { target: ':empty' });
    // A contributed column is capped so it cannot squeeze the 1fr chart area.
    expect(column).toHaveStyleRule('max-width', 'min(400px, 33vw)');
  } finally {
    restoreDashboardStubs();
  }
});

test('renders no extension sidebar column at all in report mode', () => {
  const restoreDashboardStubs = installDashboardBuilderStubs();
  try {
    // A report renders the dashboard to a PNG that is emailed to recipients,
    // and a full-height contributed column would be captured in it. Leaving
    // the empty column behind would give anything that went looking for the
    // element somewhere to render that the guard does not cover.
    const originalHref = window.location.href;
    window.history.replaceState({}, '', '/?standalone=3');
    try {
      setup();

      expect(
        document.getElementById('superset-dashboard-extension-sidebar'),
      ).toBeNull();
    } finally {
      window.history.replaceState({}, '', originalHref);
    }
  } finally {
    restoreDashboardStubs();
  }
});

test('should render ParentSize wrapper with height 100% for tabs', async () => {
  (useStoredSidebarWidth as jest.Mock).mockImplementation(() => [
    100,
    jest.fn(),
  ]);
  (fetchFaveStar as jest.Mock).mockReturnValue({ type: 'mock-action' });
  (setActiveTab as jest.Mock).mockReturnValue({ type: 'mock-action' });

  const { findByTestId } = render(<DashboardBuilder />, {
    useRedux: true,
    store: storeWithState({
      ...mockState,
      dashboardLayout: undoableDashboardLayoutWithTabs,
    }),
    useDnd: true,
    useRouter: true,
    useTheme: true,
  });

  const gridContainer = await findByTestId('grid-container');
  const parentSizeWrapper = gridContainer.querySelector('div');
  const tabPanels = within(gridContainer).getAllByRole('tabpanel', {
    hidden: true,
  });

  expect(gridContainer).toBeInTheDocument();
  expect(parentSizeWrapper).toBeInTheDocument();
  expect(tabPanels.length).toBeGreaterThan(0);
});

test('should apply min-height to the top-level tab drop target so tabs can be dropped on dashboards with content', () => {
  (useStoredSidebarWidth as jest.Mock).mockImplementation(() => [
    100,
    jest.fn(),
  ]);
  (fetchFaveStar as jest.Mock).mockReturnValue({ type: 'mock-action' });
  (setActiveTab as jest.Mock).mockReturnValue({ type: 'mock-action' });

  const { getByTestId } = render(<DashboardBuilder />, {
    useRedux: true,
    store: storeWithState({
      ...mockState,
      dashboardLayout: undoableDashboardLayout,
      dashboardState: { ...mockState.dashboardState, editMode: true },
    }),
    useDnd: true,
    useTheme: true,
    useRouter: true,
  });

  const headerWrapper = getByTestId('dashboard-header-wrapper');

  // The Droppable inside the header should have the empty-droptarget class
  // when there are no top-level tabs and edit mode is active. Without this
  // class (and its associated min-height CSS rule), the drop target has zero
  // height and users cannot drag tabs onto dashboards that already have
  // content.
  const droptarget = headerWrapper.querySelector('.empty-droptarget');
  expect(droptarget).toBeInTheDocument();

  // Verify the StyledHeader CSS defines a non-zero min-height for
  // .empty-droptarget, derived from theme.sizeUnit * 4 to stay in sync
  // with the source rule in DashboardBuilder.tsx.
  expect(headerWrapper).toHaveStyleRule(
    'min-height',
    `${supersetTheme.sizeUnit * 4}px`,
    {
      target: '.empty-droptarget',
    },
  );
});

test('should render chart tiles with a theme-driven border at rest, see https://github.com/apache/superset/issues/41618', () => {
  (useStoredSidebarWidth as jest.Mock).mockImplementation(() => [
    100,
    jest.fn(),
  ]);
  (fetchFaveStar as jest.Mock).mockReturnValue({ type: 'mock-action' });
  (setActiveTab as jest.Mock).mockReturnValue({ type: 'mock-action' });

  const { container } = render(<DashboardBuilder />, {
    useRedux: true,
    store: storeWithState({
      ...mockState,
      dashboardLayout: undoableDashboardLayout,
    }),
    useDnd: true,
    useTheme: true,
    useRouter: true,
  });

  // StyledDashboardContent (className "dashboard-content") owns the nested
  // `.dashboard-component-chart-holder` CSS, so it's the element to assert
  // style rules against, not the individual chart holder nodes it renders.
  const dashboardContent = container.querySelector('.dashboard-content');

  expect(dashboardContent).toHaveStyleRule(
    'border',
    `1px solid ${supersetTheme.colorBorder}`,
    { target: '.dashboard-component-chart-holder' },
  );
  expect(dashboardContent).toHaveStyleRule(
    'border-radius',
    `${supersetTheme.borderRadius}px`,
    { target: '.dashboard-component-chart-holder' },
  );

  // .fade-out no longer re-declares border/border-radius (it inherits the
  // base rule above); it should still layer its own hairline box-shadow.
  expect(dashboardContent).toHaveStyleRule(
    'box-shadow',
    `0 0 0 1px ${addAlpha(supersetTheme.colorBorder, 0.5)}`,
    { target: '.dashboard-component-chart-holder.fade-out' },
  );
});

test('should maintain layout when switching between tabs', async () => {
  (useStoredSidebarWidth as jest.Mock).mockImplementation(() => [
    100,
    jest.fn(),
  ]);
  (fetchFaveStar as jest.Mock).mockReturnValue({ type: 'mock-action' });
  (setActiveTab as jest.Mock).mockReturnValue({ type: 'mock-action' });
  (setDirectPathToChild as jest.Mock).mockImplementation(arg0 => ({
    type: 'type',
    arg0,
  }));

  const { findByTestId } = render(<DashboardBuilder />, {
    useRedux: true,
    store: storeWithState({
      ...mockState,
      dashboardLayout: undoableDashboardLayoutWithTabs,
    }),
    useDnd: true,
    useRouter: true,
    useTheme: true,
  });

  const gridContainer = await findByTestId('grid-container');

  fireEvent.click(screen.getByText('tab1'));
  fireEvent.click(screen.getByText('tab2'));

  const tabPanels = within(gridContainer).getAllByRole('tabpanel', {
    hidden: true,
  });

  expect(gridContainer).toBeInTheDocument();
  expect(tabPanels.length).toBeGreaterThan(0);
});

const dashboardPreviewState = {
  isPanelOpen: true,
  entityType: 'dashboard',
  include: 'all',
  preview: {
    entityUuid: 'dash-uuid',
    versionUuid: 'version-uuid',
    transactionId: 7,
    headline: 'Dec 5, 2025, 12:18 PM',
    issuedAt: '2025-12-05T17:18:00',
  },
  sessionLog: [],
  restoreCount: 0,
  lastRestoredEntityUuid: null,
};

test('gates the dashboard grid while a version preview is active', async () => {
  (useStoredSidebarWidth as jest.Mock).mockImplementation(() => [
    100,
    jest.fn(),
  ]);
  (fetchFaveStar as jest.Mock).mockReturnValue({ type: 'mock-action' });
  (setActiveTab as jest.Mock).mockReturnValue({ type: 'mock-action' });

  const { findByTestId } = render(<DashboardBuilder />, {
    useRedux: true,
    store: storeWithState({
      ...mockState,
      dashboardLayout: undoableDashboardLayout,
      versionHistory: dashboardPreviewState,
    }),
    useDnd: true,
    useRouter: true,
    useTheme: true,
  });

  const gate = await findByTestId('dashboard-grid-gate');
  expect(gate).toHaveAttribute('aria-disabled', 'true');
  expect(gate).toHaveStyleRule('pointer-events', 'none');
  // Tab navigation is deliberately carved out of the gate so tabbed
  // dashboards remain navigable while previewing.
  expect(gate).toHaveStyleRule('pointer-events', 'auto', {
    target: '.ant-tabs-nav',
  });
});

test('does not gate the dashboard grid without an active preview', async () => {
  (useStoredSidebarWidth as jest.Mock).mockImplementation(() => [
    100,
    jest.fn(),
  ]);
  (fetchFaveStar as jest.Mock).mockReturnValue({ type: 'mock-action' });
  (setActiveTab as jest.Mock).mockReturnValue({ type: 'mock-action' });

  const { findByTestId } = render(<DashboardBuilder />, {
    useRedux: true,
    store: storeWithState({
      ...mockState,
      dashboardLayout: undoableDashboardLayout,
    }),
    useDnd: true,
    useRouter: true,
    useTheme: true,
  });

  const gate = await findByTestId('dashboard-grid-gate');
  expect(gate).toHaveAttribute('aria-disabled', 'false');
  expect(gate).not.toHaveStyleRule('pointer-events', 'none');
});

test('lets a keyboard user scroll a gated preview but not activate it', async () => {
  // pointer-events: none stops the mouse but not the keyboard, so the gate
  // suppresses keys. Suppressing *every* key made a long previewed dashboard
  // unreadable without a mouse (WCAG 2.1.1): scrolling is not interaction.
  (useStoredSidebarWidth as jest.Mock).mockImplementation(() => [
    100,
    jest.fn(),
  ]);
  (fetchFaveStar as jest.Mock).mockReturnValue({ type: 'mock-action' });
  (setActiveTab as jest.Mock).mockReturnValue({ type: 'mock-action' });

  const { findByTestId } = render(<DashboardBuilder />, {
    useRedux: true,
    store: storeWithState({
      ...mockState,
      dashboardLayout: undoableDashboardLayout,
      versionHistory: dashboardPreviewState,
    }),
    useDnd: true,
    useRouter: true,
    useTheme: true,
  });
  const gate = await findByTestId('dashboard-grid-gate');

  ['PageDown', 'ArrowDown', 'Home', 'End'].forEach(key => {
    expect(fireEvent.keyDown(gate, { key })).toBe(true);
  });

  // Activation still blocked — the gate's whole purpose.
  expect(fireEvent.keyDown(gate, { key: 'Enter' })).toBe(false);
});

// The empty-state call to action renders above DashboardContentWrapper, so the
// grid gate does not cover it. Previewing a version whose layout is empty would
// otherwise offer a route into edit mode over a historical snapshot.
const emptyDashboardLayout = {
  past: [],
  future: [],
  present: {
    [DASHBOARD_ROOT_ID]: {
      type: DASHBOARD_ROOT_TYPE,
      id: DASHBOARD_ROOT_ID,
      children: [DASHBOARD_GRID_ID],
    },
    [DASHBOARD_GRID_ID]: {
      type: DASHBOARD_GRID_TYPE,
      id: DASHBOARD_GRID_ID,
      children: [],
      meta: {},
    },
  },
};

const renderEmptyDashboard = (
  versionHistory?: typeof dashboardPreviewState,
) => {
  (useStoredSidebarWidth as jest.Mock).mockImplementation(() => [
    100,
    jest.fn(),
  ]);
  (fetchFaveStar as jest.Mock).mockReturnValue({ type: 'mock-action' });
  (setActiveTab as jest.Mock).mockReturnValue({ type: 'mock-action' });

  return render(<DashboardBuilder />, {
    useRedux: true,
    store: storeWithState({
      ...mockState,
      dashboardInfo: { ...mockState.dashboardInfo, dash_edit_perm: true },
      dashboardLayout: emptyDashboardLayout,
      ...(versionHistory ? { versionHistory } : {}),
    }),
    useDnd: true,
    useRouter: true,
    useTheme: true,
  });
};

test('offers the empty-state edit action to an editor', async () => {
  const { findByRole } = renderEmptyDashboard();

  expect(
    await findByRole('button', { name: 'Edit the dashboard' }),
  ).toBeVisible();
});

test('withholds the empty-state edit action while previewing a version', async () => {
  const { findByText, queryByRole } = renderEmptyDashboard(
    dashboardPreviewState,
  );

  // The empty-state message itself still describes what is on screen; only the
  // edit affordance is withdrawn.
  expect(
    await findByText('There are no charts added to this dashboard'),
  ).toBeInTheDocument();
  expect(
    queryByRole('button', { name: 'Edit the dashboard' }),
  ).not.toBeInTheDocument();
});

// Renders with the vertical filter bar open so the embed-only branches have
// a panel and a column to act on.
const renderForEmbedChecks = () => {
  (useStoredSidebarWidth as jest.Mock).mockImplementation(() => [
    100,
    jest.fn(),
  ]);
  (fetchFaveStar as jest.Mock).mockReturnValue({ type: 'mock-action' });
  (setActiveTab as jest.Mock).mockReturnValue({ type: 'mock-action' });
  return render(<DashboardBuilder />, {
    useRedux: true,
    store: storeWithState({
      ...mockState,
      dashboardLayout: undoableDashboardLayout,
    }),
    useDnd: true,
    useRouter: true,
    useTheme: true,
  });
};

test('mounts the version history column outside an embed', async () => {
  window.featureFlags = { [FeatureFlag.VersionHistory]: true };

  const { findByTestId } = renderForEmbedChecks();

  expect(
    await findByTestId('mock-dashboard-version-history'),
  ).toBeInTheDocument();
  window.featureFlags = {};
});

test('does not mount the version history column in an embed', () => {
  // Sized from 100vh, which inside an iframe pins the document to the frame
  // and reintroduces the host resize loop; guests have no history to show.
  window.featureFlags = { [FeatureFlag.VersionHistory]: true };
  (isEmbedded as jest.Mock).mockReturnValue(true);

  const { queryByTestId } = renderForEmbedChecks();

  expect(
    queryByTestId('mock-dashboard-version-history'),
  ).not.toBeInTheDocument();
  (isEmbedded as jest.Mock).mockReturnValue(false);
  window.featureFlags = {};
});

test('filters panel carries the column separator in an embed', () => {
  // The bounded bar ends at its content, so the full-height panel draws the
  // separator instead.
  (isEmbedded as jest.Mock).mockReturnValue(true);
  const nativeFiltersSpy = jest
    .spyOn(useNativeFiltersModule, 'useNativeFilters')
    .mockReturnValue({
      showDashboard: true,
      missingInitialFilters: [],
      dashboardFiltersOpen: true,
      toggleDashboardFiltersOpen: jest.fn(),
      nativeFiltersEnabled: true,
      hasFilters: true,
    });

  const { getByTestId } = renderForEmbedChecks();

  expect(getByTestId('dashboard-filters-panel')).toHaveStyleRule(
    'border-right',
    `1px solid ${supersetTheme.colorSplit}`,
  );
  nativeFiltersSpy.mockRestore();
  (isEmbedded as jest.Mock).mockReturnValue(false);
});

// Renders a dashboard previewing a historical version with a horizontal
// filter bar. Callers must call `restore()` once done.
const renderHorizontalFilterBarPreview = () => {
  window.featureFlags = { [FeatureFlag.VersionHistory]: true };
  const nativeFiltersSpy = jest
    .spyOn(useNativeFiltersModule, 'useNativeFilters')
    .mockReturnValue({
      showDashboard: true,
      missingInitialFilters: [],
      dashboardFiltersOpen: true,
      toggleDashboardFiltersOpen: jest.fn(),
      nativeFiltersEnabled: true,
      hasFilters: true,
    });
  (useStoredSidebarWidth as jest.Mock).mockImplementation(() => [
    100,
    jest.fn(),
  ]);
  (fetchFaveStar as jest.Mock).mockReturnValue({ type: 'mock-action' });
  (setActiveTab as jest.Mock).mockReturnValue({ type: 'mock-action' });
  const view = render(<DashboardBuilder />, {
    useRedux: true,
    store: storeWithState({
      ...mockState,
      dashboardInfo: {
        ...mockState.dashboardInfo,
        filterBarOrientation: FilterBarOrientation.Horizontal,
      },
      dashboardLayout: undoableDashboardLayout,
      versionHistory: dashboardPreviewState,
    }),
    useDnd: true,
    useRouter: true,
    useTheme: true,
  });
  const restore = () => {
    nativeFiltersSpy.mockRestore();
    window.featureFlags = {};
  };
  return { ...view, restore };
};

test('renders the preview banner in the sticky header, after the horizontal filter bar', async () => {
  // In the sticky header, the banner never meets the filter bar, and the
  // measured header height (and every offset derived from it) includes it.
  const { findByTestId, getByTestId, restore } =
    renderHorizontalFilterBarPreview();
  try {
    const banner = await findByTestId('version-preview-banner');
    const header = getByTestId('dashboard-header-wrapper');
    const gate = within(header).getByTestId('dashboard-filter-bar-gate');

    expect(header).toContainElement(banner);
    expect(
      gate.compareDocumentPosition(banner) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
  } finally {
    restore();
  }
});

test('backs the preview banner with an opaque slot', async () => {
  // The sticky header is transparent; the slot keeps content scrolled
  // beneath it from showing through the banner's rounded corners.
  const { findByTestId, restore } = renderHorizontalFilterBarPreview();
  try {
    const slot = await findByTestId('dashboard-preview-banner-slot');

    expect(slot).toContainElement(await findByTestId('version-preview-banner'));
    expect(slot).toHaveStyleRule('background-color', supersetTheme.colorBgBase);
  } finally {
    restore();
  }
});

test('dims the horizontal filter bar during a preview without making the gate see-through', async () => {
  const { findByTestId, restore } = renderHorizontalFilterBarPreview();
  try {
    const gate = await findByTestId('dashboard-filter-bar-gate');

    expect(gate).not.toHaveStyleRule('opacity', '0.5');
    expect(gate).toHaveStyleRule('background-color', supersetTheme.colorBgBase);
    expect(gate).toHaveStyleRule('opacity', '0.5', { target: '>*' });
  } finally {
    restore();
  }
});

test('entering edit mode closes history and allows reopening after editing', async () => {
  const originalHref = window.location.href;
  window.history.replaceState({}, '', '/?version_history=true');
  window.featureFlags = { [FeatureFlag.VersionHistory]: true };
  jest
    .mocked(DashboardVersionHistory)
    .mockImplementation(
      jest.requireActual('src/features/versionHistory/DashboardVersionHistory')
        .default,
    );
  jest.mocked(useStoredSidebarWidth).mockReturnValue([100, jest.fn()]);
  jest.mocked(fetchFaveStar).mockReturnValue(async () => {});
  jest.mocked(setActiveTab).mockReturnValue(() => ({
    type: 'SET_ACTIVE_TAB',
    prevTabId: undefined,
    activeTabs: [],
    inactiveTabs: [],
  }));
  const store = storeWithState({
    ...mockState,
    dashboardLayout: undoableDashboardLayout,
  });
  const { unmount } = render(<DashboardBuilder />, {
    store,
    useRedux: true,
    useDnd: true,
    useRouter: true,
    useTheme: true,
  });
  try {
    expect(await screen.findByTestId('mock-history-panel')).toBeInTheDocument();
    act(() => {
      store.dispatch(setEditMode(true));
    });
    expect(
      screen.getByTestId('mock-builder-component-pane'),
    ).toBeInTheDocument();
    expect(
      screen.getByTestId('dashboard-version-history-column'),
    ).toHaveAttribute('hidden');
    expect(screen.queryByTestId('mock-history-panel')).not.toBeInTheDocument();
    expect(store.getState().versionHistory.isPanelOpen).toBe(false);
    act(() => {
      store.dispatch(setEditMode(false));
    });
    expect(
      screen.getByTestId('dashboard-version-history-column'),
    ).not.toHaveAttribute('hidden');
    expect(screen.queryByTestId('mock-history-panel')).not.toBeInTheDocument();
    act(() => {
      store.dispatch(openVersionHistoryPanel('dashboard'));
    });
    expect(await screen.findByTestId('mock-history-panel')).toBeInTheDocument();
    expect(
      screen.queryByTestId('mock-builder-component-pane'),
    ).not.toBeInTheDocument();
  } finally {
    unmount();
    window.history.replaceState({}, '', originalHref);
    window.featureFlags = {};
    jest
      .mocked(DashboardVersionHistory)
      .mockImplementation(() => (
        <aside data-test="mock-dashboard-version-history" />
      ));
  }
});

test('restored dashboard hydration survives entering edit mode', async () => {
  window.featureFlags = { [FeatureFlag.VersionHistory]: true };
  jest
    .mocked(DashboardVersionHistory)
    .mockImplementation(
      jest.requireActual('src/features/versionHistory/DashboardVersionHistory')
        .default,
    );
  jest
    .mocked(useDashboardVersionPreview)
    .mockImplementation(
      jest.requireActual(
        'src/features/versionHistory/useDashboardVersionPreview',
      ).useDashboardVersionPreview,
    );
  jest.mocked(hydrateDashboard).mockClear();
  let finishHydration!: (value: DashboardHydrationData) => void;
  jest.mocked(fetchDashboardHydrationData).mockImplementation(
    () =>
      new Promise(resolve => {
        finishHydration = resolve;
      }),
  );
  jest.mocked(useStoredSidebarWidth).mockReturnValue([100, jest.fn()]);
  jest.mocked(fetchFaveStar).mockReturnValue(async () => {});
  jest.mocked(setActiveTab).mockReturnValue(() => ({
    type: 'SET_ACTIVE_TAB',
    prevTabId: undefined,
    activeTabs: [],
    inactiveTabs: [],
  }));
  const store = storeWithState({
    ...mockState,
    dashboardInfo: { ...mockState.dashboardInfo, uuid: 'dashboard-uuid' },
    dashboardLayout: undoableDashboardLayout,
  });
  store.dispatch(openVersionHistoryPanel('dashboard'));
  const { unmount } = render(<DashboardBuilder />, {
    store,
    useRedux: true,
    useDnd: true,
    useRouter: true,
    useTheme: true,
  });
  try {
    await screen.findByTestId('mock-history-panel');
    act(() => store.dispatch(versionRestored('dashboard-uuid')));
    await waitFor(() =>
      expect(fetchDashboardHydrationData).toHaveBeenCalledWith(1234),
    );
    act(() => store.dispatch(setEditMode(true)));
    await act(async () =>
      finishHydration({
        dashboard: {
          ...mockState.dashboardInfo,
          url: '/dashboard/1234/',
          dashboard_title: 'Restored dashboard',
          thumbnail_url: null,
          published: true,
          changed_by_name: 'Editor',
          changed_on: '2026-10-29',
          charts: [],
          is_managed_externally: false,
          metadata: {},
          position_data: null,
        },
        charts: [],
      }),
    );
    await waitFor(() => expect(hydrateDashboard).toHaveBeenCalledTimes(1));
  } finally {
    unmount();
    window.featureFlags = {};
    jest.mocked(useDashboardVersionPreview).mockReset();
    jest.mocked(fetchDashboardHydrationData).mockReset();
    jest
      .mocked(DashboardVersionHistory)
      .mockImplementation(() => (
        <aside data-test="mock-dashboard-version-history" />
      ));
  }
});
test.each([true, false])(
  'embedded hideTitle runs the timer only when refresh is allowed (%s)',
  async allowed => {
    const flags = window.featureFlags;
    window.featureFlags = { ...flags, [FeatureFlag.AutoRefreshPolicy]: true };
    jest.useFakeTimers();
    jest.mocked(onRefresh).mockClear();
    const restoreDashboardStubs = installDashboardBuilderStubs();
    try {
      render(
        <UiConfigContext.Provider
          value={{
            hideTitle: true,
            hideTab: false,
            hideNav: false,
            hideChartControls: false,
            emitDataMasks: false,
            emitLoadEvents: false,
            showRowLimitWarning: false,
          }}
        >
          <DashboardBuilder />
        </UiConfigContext.Provider>,
        {
          useRedux: true,
          useRouter: true,
          store: storeWithState({
            ...mockState,
            dashboardState: {
              ...mockState.dashboardState,
              sliceIds: [1],
              refreshFrequency: 60,
            },
            dashboardInfo: {
              ...mockState.dashboardInfo,
              metadata: {
                auto_refresh_policy: { auto_refresh_allowed: allowed },
              },
            },
            charts: {
              1: {
                id: 1,
                chartStatus: 'rendered',
                latestQueryFormData: { datasource: '1__table' },
              },
            },
            dashboardLayout: undoableDashboardLayout,
          }),
          useDnd: true,
          useTheme: true,
        },
      );

      expect(
        screen.getByTestId('mock-headless-auto-refresh'),
      ).toBeInTheDocument();
      await act(async () => {
        jest.advanceTimersByTime(60000);
      });
      expect(onRefresh).toHaveBeenCalledTimes(allowed ? 1 : 0);
    } finally {
      restoreDashboardStubs();
      jest.useRealTimers();
      window.featureFlags = flags;
    }
  },
);

const renderWithFilterBar = (orientation: FilterBarOrientation) => {
  const nativeFiltersSpy = jest
    .spyOn(useNativeFiltersModule, 'useNativeFilters')
    .mockReturnValue({
      showDashboard: true,
      missingInitialFilters: [],
      dashboardFiltersOpen: true,
      toggleDashboardFiltersOpen: jest.fn(),
      nativeFiltersEnabled: true,
      hasFilters: true,
    });
  (useStoredSidebarWidth as jest.Mock).mockImplementation(() => [
    100,
    jest.fn(),
  ]);
  (fetchFaveStar as jest.Mock).mockReturnValue({ type: 'mock-action' });
  (setActiveTab as jest.Mock).mockReturnValue({ type: 'mock-action' });
  const view = render(<DashboardBuilder />, {
    useRedux: true,
    store: storeWithState({
      ...mockState,
      dashboardInfo: {
        ...mockState.dashboardInfo,
        filterBarOrientation: orientation,
      },
      dashboardLayout: undoableDashboardLayout,
    }),
    useDnd: true,
    useRouter: true,
    useTheme: true,
  });
  return { ...view, restore: () => nativeFiltersSpy.mockRestore() };
};

test.each([FilterBarOrientation.Vertical, FilterBarOrientation.Horizontal])(
  'renders a single screen-reader Filters heading for the %s filter bar',
  orientation => {
    const { restore } = renderWithFilterBar(orientation);
    try {
      expect(
        screen.getAllByRole('heading', { level: 2, name: 'Filters' }),
      ).toHaveLength(1);
    } finally {
      restore();
    }
  },
);

test.each([FilterBarOrientation.Vertical, FilterBarOrientation.Horizontal])(
  'renders no Filters heading for the hidden %s filter bar in report mode',
  orientation => {
    const originalHref = window.location.href;
    window.history.replaceState({}, '', '/?standalone=3');
    const { restore } = renderWithFilterBar(orientation);
    try {
      expect(
        screen.queryByRole('heading', { level: 2, name: 'Filters' }),
      ).not.toBeInTheDocument();
    } finally {
      restore();
      window.history.replaceState({}, '', originalHref);
    }
  },
);

test('renders a screen-reader heading for the dashboard content', () => {
  const { restore } = renderWithFilterBar(FilterBarOrientation.Vertical);
  try {
    expect(
      screen.getByRole('heading', { level: 2, name: 'Dashboard content' }),
    ).toBeInTheDocument();
  } finally {
    restore();
  }
});

test('the initial filter error names the auto-select setting', () => {
  const nativeFiltersSpy = jest
    .spyOn(useNativeFiltersModule, 'useNativeFilters')
    .mockReturnValue({
      showDashboard: true,
      missingInitialFilters: ['Auto'],
      dashboardFiltersOpen: true,
      toggleDashboardFiltersOpen: jest.fn(),
      nativeFiltersEnabled: true,
      hasFilters: true,
    });
  const { getByText } = renderForEmbedChecks();
  expect(
    getByText(/Auto-select when only one value is available/),
  ).toBeInTheDocument();
  nativeFiltersSpy.mockRestore();
});
